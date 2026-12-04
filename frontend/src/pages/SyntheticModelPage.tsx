import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ArrowLeft, Download, FlaskConical, Loader2, Play, Printer } from 'lucide-react'
import { Link } from 'react-router'
import { checkSyntheticCards, DEMO_VERDICTS, getSyntheticExamples } from '@/api/synthetic'
import type { DemoVerdict, SyntheticReport } from '@/api/synthetic'
import { Logo } from '@/components/Logo'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { useTitle } from '@/lib/use-title'

const MAX_FILE_BYTES = 950_000 // Leave room for the request's JSON wrapper.
const MAX_CARDS = 32
const SELECT_CLASS = 'min-h-11 w-full rounded-lg border bg-background px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-primary disabled:opacity-50'
const COLORS: Record<DemoVerdict, string> = {
  no_obstacles_found: 'border-green-200 bg-green-50 text-green-900',
  conditional: 'border-amber-200 bg-amber-50 text-amber-900',
  obstacle_found: 'border-red-200 bg-red-50 text-red-900',
  insufficient_data: 'border-blue-200 bg-blue-50 text-blue-900',
}

function saveFile(filename: string, text: string, type = 'application/json') {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function parseCards(text: string): Record<string, unknown>[] {
  let value: unknown
  try {
    value = JSON.parse(text)
  } catch {
    try {
      value = text.split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line) as unknown)
    } catch {
      throw new Error('Не удалось прочитать файл. Нужна карточка JSON, массив карточек или JSONL — по одной карточке на строку.')
    }
  }
  const cards: unknown[] = Array.isArray(value) ? value : [value]
  if (!cards.length || cards.length > MAX_CARDS) throw new Error(`В одном файле должно быть от 1 до ${MAX_CARDS} карточек.`)
  if (cards.some((card) => !card || typeof card !== 'object' || Array.isArray(card))) {
    throw new Error('Каждая карточка должна быть JSON-объектом.')
  }
  if (new TextEncoder().encode(JSON.stringify({ cards })).length > 1_000_000) {
    throw new Error('Карточки слишком большие. Выберите файл меньшего размера.')
  }
  return cards as Record<string, unknown>[]
}

function DemoReport({ report }: { report: SyntheticReport }) {
  return (
    <article aria-labelledby="demo-report-title" className="space-y-6">
      <section className={`rounded-2xl border p-6 sm:p-8 ${COLORS[report.demo_verdict]}`}>
        <p className="text-sm font-medium">Учебный отчёт · искусственная карточка</p>
        <h2 id="demo-report-title" className="mt-2 text-3xl font-semibold">{report.demo_verdict_label}</h2>
        <p className="mt-3 max-w-3xl leading-relaxed">{report.guidance}</p>
        <p className="mt-4 break-all text-sm">{report.card_id} · {report.cadastral_number}</p>
        <p className="mt-3 text-sm font-medium">Результат требует проверки человеком.</p>
      </section>

      {report.expected_label && (
        <section className="rounded-2xl border bg-card p-6">
          <h3 className="text-xl font-semibold">Сравнение с учебной меткой</h3>
          <p className="mt-2 text-sm">Метка генератора: {report.expected_label}.</p>
          <p className={`mt-2 text-sm font-medium ${report.matches_target ? 'text-green-800' : 'text-amber-800'}`}>
            {report.matches_target ? 'Прогноз совпал с меткой генератора.' : 'Прогноз не совпал с меткой генератора — это ошибка модели на данном примере.'}
          </p>
          <p className="mt-2 text-xs text-muted-foreground">Эта метка используется только для сравнения и не передаётся модели как признак.</p>
        </section>
      )}

      <div className="grid items-start gap-6 lg:grid-cols-2">
        <section className="rounded-2xl border bg-card p-6">
          <h3 className="text-xl font-semibold">Исходные данные карточки</h3>
          <dl className="mt-4 divide-y text-sm">
            {report.facts.map((fact) => (
              <div key={fact.label} className="grid grid-cols-2 gap-4 py-3">
                <dt className="text-muted-foreground">{fact.label}</dt>
                <dd className="break-words font-medium">{fact.value}</dd>
              </div>
            ))}
          </dl>
        </section>
        <section className="rounded-2xl border bg-card p-6">
          <h3 className="text-xl font-semibold">Как модель пришла к результату</h3>
          <p className="mt-2 text-sm text-muted-foreground">Последовательность проверок в обученном дереве решений.</p>
          <ol className="mt-4 list-decimal space-y-3 pl-5 text-sm leading-relaxed marker:font-semibold marker:text-primary">
            {report.explanation.map((step, index) => <li key={index} className="pl-1">{step}</li>)}
          </ol>
        </section>
      </div>

      <section className="rounded-2xl border bg-card p-6">
        <h3 className="text-xl font-semibold">Распределение учебных примеров</h3>
        <p className="mt-2 text-sm text-muted-foreground">{report.scores_meaning}.</p>
        <dl className="mt-5 grid gap-5 sm:grid-cols-2">
          {Object.entries(DEMO_VERDICTS).map(([key, label]) => {
            const percent = report.class_shares[key as DemoVerdict] * 100
            return (
              <div key={key}>
                <div className="mb-2 flex justify-between gap-3 text-sm">
                  <dt>{label}</dt><dd className="font-semibold tabular-nums">{percent.toFixed(1)}%</dd>
                </div>
                <div className="h-2 overflow-hidden rounded-full bg-muted" aria-hidden>
                  <div className="h-full rounded-full bg-primary" style={{ width: `${percent}%` }} />
                </div>
              </div>
            )
          })}
        </dl>
      </section>
      <p className="text-sm text-muted-foreground">{report.notice}</p>
      <p className="text-xs text-muted-foreground">Модель {report.model_version} · {new Date(report.generated_at).toLocaleString('ru-RU')}</p>
    </article>
  )
}

export function SyntheticModelPage() {
  useTitle('Учебная модель')
  const examples = useQuery({ queryKey: ['synthetic-examples'], queryFn: getSyntheticExamples, retry: false })
  const check = useMutation({ mutationFn: checkSyntheticCards })
  const [selectedExample, setSelectedExample] = useState(0)
  const [fileCards, setFileCards] = useState<Record<string, unknown>[] | null>(null)
  const [filename, setFilename] = useState('')
  const [fileError, setFileError] = useState<string | null>(null)
  const [reading, setReading] = useState(false)
  const [reportIndex, setReportIndex] = useState(0)
  const example = examples.data?.examples[selectedExample]
  const cards = fileCards ?? (example ? [example.card] : [])
  const reports = check.data?.reports ?? []
  const report = reports[reportIndex]
  const busy = reading || check.isPending

  const upload = async (file: File | undefined) => {
    if (!file) return
    check.reset()
    setFileError(null)
    setFileCards([])
    setFilename(file.name)
    setReading(true)
    try {
      if (file.size > MAX_FILE_BYTES) throw new Error('Максимальный размер файла — 950 КБ.')
      setFileCards(parseCards(await file.text()))
    } catch (error) {
      setFileError(error instanceof Error ? error.message : 'Не удалось прочитать файл.')
    } finally {
      setReading(false)
    }
  }

  return (
    <div className="flex min-h-svh flex-col">
      <header className="border-b bg-card print:hidden">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-4 sm:px-6">
          <Link to="/model-demo" aria-label="ПРАВОЗОР — учебная модель"><Logo /></Link>
          <Button asChild variant="ghost" className="min-h-11"><Link to="/checks"><ArrowLeft aria-hidden />В кабинет</Link></Button>
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 space-y-6 px-4 py-8 sm:px-6 print:p-0">
        <div>
          <p className="mb-2 flex items-center gap-2 text-sm font-medium text-primary"><FlaskConical aria-hidden className="size-4" />Песочница ПРАВОЗОР</p>
          <h1 className="text-3xl font-semibold sm:text-4xl">Учебная модель</h1>
          <p className="mt-3 max-w-2xl text-muted-foreground">Проверьте искусственную карточку участка и посмотрите, как модель оценивает возможность размещения склада.</p>
        </div>
        <Alert>
          <FlaskConical aria-hidden />
          <AlertTitle>Искусственные данные и учебные выводы</AlertTitle>
          <AlertDescription>Модель обучена на выдуманных сценариях. Этот отчёт показывает работу модели и не оценивает реальный участок.</AlertDescription>
        </Alert>

        <section aria-labelledby="input-title" className="space-y-5 rounded-2xl border bg-card p-6 print:hidden">
          <h2 id="input-title" className="text-xl font-semibold">1. Выберите карточки</h2>
          {examples.isPending && <p role="status" className="text-sm text-muted-foreground">Загружаем учебные примеры…</p>}
          {examples.isError && (
            <Alert variant="destructive" role="alert">
              <AlertDescription>
                <p>Не удалось загрузить примеры: {examples.error.message}</p>
                <Button variant="outline" className="mt-3 min-h-11" onClick={() => void examples.refetch()}>Повторить загрузку</Button>
              </AlertDescription>
            </Alert>
          )}
          <div className="grid gap-6 md:grid-cols-2">
            <div className="space-y-2">
              <label htmlFor="demo-example" className="text-sm font-medium">Готовый учебный пример</label>
              <select id="demo-example" className={SELECT_CLASS} value={fileCards !== null ? '' : selectedExample}
                disabled={busy || !examples.data} onChange={(event) => {
                  setSelectedExample(Number(event.target.value)); setFileCards(null); setFilename(''); setFileError(null); check.reset()
                }}>
                {fileCards !== null && <option value="" disabled>Используется загруженный файл</option>}
                {examples.data?.examples.map((item, index) => <option key={index} value={index}>{item.title}</option>)}
              </select>
              <p className="text-xs text-muted-foreground">Четыре примера из отложенной выборки. Можно скачать карточку, изменить её и загрузить снова.</p>
            </div>
            <div className="space-y-2">
              <label htmlFor="demo-file" className="text-sm font-medium">Или загрузите свои искусственные карточки</label>
              <input id="demo-file" type="file" accept=".json,.jsonl,application/json" disabled={busy}
                aria-describedby="demo-file-hint" aria-invalid={Boolean(fileError)}
                className="block min-h-11 w-full rounded-lg border p-2 text-sm file:mr-3 file:cursor-pointer file:rounded-md file:border-0 file:bg-muted file:px-3 file:py-1 disabled:opacity-50"
                onChange={(event) => { void upload(event.target.files?.[0]); event.target.value = '' }} />
              <p id="demo-file-hint" className="text-xs text-muted-foreground">JSON, массив JSON или JSONL · до 32 карточек · до 950 КБ. Нужен формат учебного генератора.</p>
            </div>
          </div>
          {fileError && <p role="alert" className="text-sm text-destructive">{fileError}</p>}
          <div className="flex flex-wrap items-center gap-3 border-t pt-5">
            <Button className="min-h-11 px-5" disabled={busy || !cards.length || Boolean(fileError)} onClick={() => { setReportIndex(0); check.mutate(cards) }}>
              {check.isPending ? <Loader2 aria-hidden className="animate-spin" /> : <Play aria-hidden />}
              {check.isPending ? 'Модель проверяет…' : `Проверить ${cards.length > 1 ? `карточки (${cards.length})` : 'карточку'}`}
            </Button>
            <Button variant="outline" className="min-h-11" disabled={busy || !cards.length} onClick={() => saveFile('synthetic-cards.json', JSON.stringify(cards.length === 1 ? cards[0] : cards, null, 2))}>
              <Download aria-hidden />Скачать карточки
            </Button>
            <p className="min-w-0 break-all text-xs text-muted-foreground">{reading ? 'Читаем файл…' : filename ? `${filename} · карточек: ${cards.length}` : example?.card.card_id as string}</p>
          </div>
          {check.isError && <Alert variant="destructive" role="alert"><AlertDescription>{check.error.message}</AlertDescription></Alert>}
          <p role="status" aria-live="polite" className="sr-only">{check.isPending ? 'Выполняется проверка моделью.' : reports.length ? `Готово отчётов: ${reports.length}.` : ''}</p>
        </section>

        {report ? (
          <>
            <div className="flex flex-wrap items-center justify-between gap-4 print:hidden">
              <h2 className="text-2xl font-semibold">2. Результат проверки</h2>
              <div className="flex flex-wrap gap-2">
                <Button variant="outline" className="min-h-11" onClick={() => saveFile('pravozor-synthetic-reports.json', JSON.stringify(reports, null, 2))}><Download aria-hidden />Скачать отчёты</Button>
                <Button variant="outline" className="min-h-11" onClick={() => window.print()}><Printer aria-hidden />Печать / PDF</Button>
              </div>
            </div>
            {reports.length > 1 && <div className="space-y-2 print:hidden">
              <label htmlFor="demo-report-select" className="text-sm font-medium">Отчёт по карточке ({reports.length})</label>
              <select id="demo-report-select" className={SELECT_CLASS} value={reportIndex} onChange={(event) => setReportIndex(Number(event.target.value))}>
                {reports.map((item, index) => <option key={index} value={index}>{item.card_id} — {item.demo_verdict_label}</option>)}
              </select>
            </div>}
            <DemoReport report={report} />
          </>
        ) : <p className="rounded-2xl border border-dashed p-8 text-center text-sm text-muted-foreground print:hidden">После проверки здесь появится отчёт с прогнозом модели и объяснением решения.</p>}
      </main>
      <footer className="border-t px-4 py-6 text-center text-xs text-muted-foreground print:hidden">ПРАВОЗОР · Учебная модель · Карточки и отчёты не сохраняются на сервере. Скачайте результат до обновления страницы.</footer>
    </div>
  )
}
