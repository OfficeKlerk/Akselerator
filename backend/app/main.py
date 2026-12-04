import re
import zipfile
from urllib.parse import quote
from contextlib import asynccontextmanager
from typing import Literal, Annotated

from fastapi import APIRouter, FastAPI, HTTPException, Query, Response, UploadFile, File
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import auth, nspd, official, evidence, extracts, gar, check_storage
from .auth import CurrentUser, Db
from .db import Check, init_db
from .pipeline import run_check
from .report import render_pdf
from .synthetic_api import router as synthetic_router

CADASTRAL = r"^\d{2}:\d{2}:\d{6,7}:\d{1,7}$"


class CheckIn(BaseModel):
    cadastral_number: str = Field(pattern=CADASTRAL)
    purpose: Literal["warehouse", "izhs", "mkd"]
    freshness_days: dict[str, Annotated[int, Field(strict=True, ge=0, le=3650)]] = Field(default_factory=dict)


def _summary(c: Check) -> dict:
    return {
        "id": c.id,
        "cadastral_number": c.cadastral_number,
        "purpose": c.purpose,
        "status": c.status,
        "address": c.address,
        "overall_level": c.overall_level,
        "created_at": c.created_at.isoformat(),
    }


def _own_check(db, user, check_id: str) -> Check:
    check = db.get(Check, check_id)
    # чужая проверка — тоже 404, чтобы не раскрывать её существование
    if check is None or check.user_id != user.id:
        raise HTTPException(404, "Проверка не найдена")
    return check


api = APIRouter(prefix="/api")
api.include_router(auth.router)


@api.get('/parcels/search')
def address_search(user: CurrentUser, db: Db, address: str = Query(min_length=3, max_length=250)):
    try:
        candidates = gar.search(db, address)
    except (gar.SQLAlchemyError, ValueError):
        return dict(candidates=[], truncated=False, message='Источник ГАР недоступен. Введите кадастровый номер.')
    return dict(candidates=candidates, truncated=len(candidates) > 50,
        message='Выберите участок или уточните адрес.' if candidates else
        'В загруженных сведениях ГАР не удалось подтвердить связь адреса с участком. Введите кадастровый номер.')


@api.get("/parcels")
def parcel(user: CurrentUser, db: Db, cadastral_number: str = Query(pattern=CADASTRAL)):
    if cadastral_number.startswith('77:'):
        return official.parcel(db, cadastral_number)
    try:
        return nspd.fetch_parcel(cadastral_number)
    except nspd.ParcelError as e:
        raise HTTPException(e.status, str(e)) from None


@api.get("/parcels/at-point")
def parcel_at_point(user: CurrentUser, lat: float = Query(ge=-90, le=90), lng: float = Query(ge=-180, le=180)):
    try:
        return nspd.fetch_parcel_at(lat, lng)
    except nspd.ParcelError as e:
        raise HTTPException(e.status, str(e)) from None


@api.get("/checks")
def list_checks(user: CurrentUser, db: Db):
    checks = db.scalars(
        select(Check).where(Check.user_id == user.id).order_by(Check.created_at.desc())
    )
    return [_summary(c) for c in checks]


@api.post("/checks", status_code=202)
def create_check(body: CheckIn, user: CurrentUser, db: Db):
    if body.purpose == 'warehouse' and not body.cadastral_number.startswith('77:'):
        raise HTTPException(422, 'Пилот для отдельного склада доступен только в Москве (77:).')
    policy = evidence.default_policy()
    if any(k not in policy or isinstance(v, bool) or not 0 <= v <= 3650 for k, v in body.freshness_days.items()):
        raise HTTPException(422, 'Для известных проверок свежесть задаётся числом дней от 0 до 3650.')
    policy.update(body.freshness_days)
    check = Check(user_id=user.id, **body.model_dump(exclude={'freshness_days'}))
    db.add(check)
    db.flush()
    check_storage.set_context(check, dict(freshness_days=policy, documents=[], observations=[]))
    db.commit()
    try:
        run_check.delay(check.id)
    except Exception:
        # очередь недоступна — не оставляем проверку висеть в статусе «в очереди»
        check.status, check.stage_message, check.error = "failed", None, "Сервис проверки временно недоступен."
        db.commit()
        raise HTTPException(503, "Сервис проверки временно недоступен. Попробуйте позже.") from None
    return {"id": check.id, "status": "queued"}


@api.get("/checks/{check_id}")
def get_check(check_id: str, user: CurrentUser, db: Db):
    check = _own_check(db, user, check_id)
    return {
        **_summary(check),
        "stage_message": check.stage_message,
        "error": check.error,
        "report": {k: v for k, v in check.report.items() if k != '_check_context'} if check.report and 'parcel' in check.report else None,
        "next_action": check.report.get('next_action') if check.report else None,
        "documents": check_storage.context(check)['documents'],
    }


@api.post('/checks/{check_id}/documents')
def upload_document(check_id: str, user: CurrentUser, db: Db, file: UploadFile = File(...)):
    check = _own_check(db, user, check_id)
    if check.purpose != 'warehouse' or not check.cadastral_number.startswith('77:'):
        raise HTTPException(422, 'Загрузка доступна для московского пилота «склад».')
    if check.status != 'done':
        raise HTTPException(409, 'Дождитесь предварительного отчёта.')
    raw = file.file.read(extracts.MAX_FILE_BYTES + 1)
    file.file.close()
    if len(raw) > extracts.MAX_FILE_BYTES:
        raise HTTPException(413, 'Максимальный размер ZIP/XML — 32 МБ.')
    created_document = None
    try:
        # Serialize uploads/recomputation against this check on PostgreSQL.
        db.scalar(select(Check).where(Check.id == check_id).with_for_update())
        previous = {d['id'] for d in check_storage.context(check)['documents']}
        document = extracts.ingest(db, check, raw, file.filename)
        if document['id'] not in previous:
            created_document = document['id']
        report = official.build_report(db, check.cadastral_number, check.id)
        check.report, check.overall_level, check.error = report, report['overall_level'], None
        db.commit()
    except (ValueError, zipfile.BadZipFile) as exc:
        db.rollback()
        if created_document:
            check_storage.remove_uncommitted(check_id, created_document)
        raise HTTPException(422, str(exc)) from None
    except OSError:
        db.rollback()
        if created_document:
            check_storage.remove_uncommitted(check_id, created_document)
        raise HTTPException(503, 'Хранилище оригиналов недоступно. Прежний отчёт сохранён.') from None
    except Exception:
        db.rollback()
        if created_document:
            check_storage.remove_uncommitted(check_id, created_document)
        raise
    return get_check(check_id, user, db)


@api.get('/checks/{check_id}/documents/{document_id}')
def original_document(check_id: str, document_id: str, user: CurrentUser, db: Db):
    check = _own_check(db, user, check_id)
    document = next((d for d in check_storage.context(check)['documents'] if d['id'] == document_id), None)
    if document is None:
        raise HTTPException(404, 'Документ не найден')
    try:
        content = check_storage.read_original(check_id, document_id)
    except (OSError, ValueError):
        raise HTTPException(404, 'Оригинал документа недоступен') from None
    return Response(content, media_type='application/octet-stream',
        headers={'Content-Disposition': "attachment; filename=\"egrn-original\"; filename*=UTF-8''" + quote(document['filename'], safe=''),
                 'Cache-Control': 'private, no-store'})


@api.get("/checks/{check_id}/report.pdf")
def report_pdf(check_id: str, user: CurrentUser, db: Db):
    check = _own_check(db, user, check_id)
    if check.report is None or 'parcel' not in check.report:
        raise HTTPException(409, "Отчёт ещё не готов")
    filename = "pravozor-" + re.sub(r"\D", "-", check.cadastral_number) + ".pdf"
    return Response(
        render_pdf(check.report, check.purpose),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="ПРАВОЗОР API", lifespan=lifespan)
app.include_router(api)
app.include_router(synthetic_router)
