"""Read-only access to an already existing GAR source. No schema/import/deployment."""
from functools import lru_cache
import json
import os
import re

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

SOURCE_URL = 'https://www.nalog.gov.ru/opendata/7707329152-fias/'


def normalize(value):
    value = re.sub(r'\bпр-кт\b|\bпр-т\b', 'проспект', value.casefold())
    value = re.sub(r'\bр-н\b', 'район', value)
    words = re.findall(r'\w+', value.replace('ё', 'е'))
    aliases = {'улица': 'ул', 'город': 'г', 'земельный': '', 'участок': 'зу', 'владение': 'вл', 'просп': 'проспект'}
    return ' ' + ' '.join(aliases.get(w, w) for w in words if aliases.get(w, w)) + ' '


@lru_cache(maxsize=1)
def _engine(url):
    if not url.startswith(('postgresql://', 'postgresql+psycopg://')):
        raise ValueError('Адаптер ГАР ожидает существующий PostgreSQL и read-only учётную запись')
    if url.startswith('postgresql://'):
        url = url.replace('postgresql://', 'postgresql+psycopg://', 1)
    return create_engine(url, pool_pre_ping=True, connect_args={'connect_timeout': 5})


class GarAccess:
    """The relation is supplied by the existing source owner, never created here."""
    def __init__(self, engine=None, relation=None):
        self.engine = engine
        self.relation = relation or os.environ.get('GAR_RELATION', 'pravozor_gar_parcels')
        if not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*(\.[a-zA-Z_][a-zA-Z_0-9]*)?', self.relation):
            raise ValueError('Некорректное имя существующего источника ГАР')

    def _read(self, number=None, query=None):
        url = os.environ.get('GAR_DATABASE_URL')
        if self.engine is None and not url:
            return []
        engine = self.engine or _engine(url)
        filters = ["cadastral_number LIKE '77:%'", "object_type = 'STEAD'", 'is_active = true', 'is_actual = true']
        parameters = {}
        if number is not None:
            filters.append('cadastral_number = :number')
            parameters['number'] = number
        if query is not None:
            tokens = normalize(query).split()
            if not tokens:
                return []
            for i, token in enumerate(tokens):
                filters.append(f"normalized LIKE :token{i} ESCAPE '!' ")
                parameters[f'token{i}'] = '% ' + token.replace('!', '!!').replace('%', '!%').replace('_', '!_') + ' %'
        conditions = ' AND '.join(filters)
        # Limit unique parcels, not address rows, so aliases cannot cause false uniqueness.
        sql = f'''SELECT object_id, address, cadastral_number, source FROM {self.relation}
                  WHERE {conditions} AND cadastral_number IN (
                      SELECT DISTINCT cadastral_number FROM {self.relation}
                      WHERE {conditions} ORDER BY cadastral_number LIMIT 51)
                  ORDER BY address, object_id'''
        with engine.connect() as connection:
            connection.execute(text('SET TRANSACTION READ ONLY'))
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            rows = connection.execute(text(sql), parameters).mappings().all()
        result = {}
        for row in rows:
            source = row['source']
            if isinstance(source, str):
                source = json.loads(source)
            if not isinstance(source, dict) or not source.get('date') or not source.get('parameter_id'):
                continue
            if not re.fullmatch(r'77:\d{2}:\d{6,7}:\d{1,7}', row['cadastral_number']):
                continue
            result.setdefault(row['cadastral_number'], dict(address=row['address'],
                cadastral_number=row['cadastral_number'], gar_id=str(row['object_id']), source=source))
        return list(result.values())

    def search(self, query):
        return self._read(query=query)

    def for_number(self, number):
        return next(iter(self._read(number=number)), None)


def access():
    return GarAccess()


def search(session, query):
    return access().search(query)
