import { useRef, useState } from 'react'
import type { Check } from '@/api/types'
import { useUploadExtract } from '@/api/checks'
import { Button } from '@/components/ui/button'

export function ExtractUpload({ check }: { check: Check }) {
  const input = useRef<HTMLInputElement>(null)
  const upload = useUploadExtract(check.id)
  const [copied, setCopied] = useState(false)
  const [copyError, setCopyError] = useState(false)
  const next = check.next_action
  if (!next || next.type !== 'upload_egrn_extract') return null
  return <section className="rounded-2xl border bg-card p-6 space-y-3" aria-labelledby="extract-title">
    <h2 id="extract-title" className="text-xl font-semibold">Добавьте выписку, чтобы продолжить проверку.</h2>
    <p>Участок <span className="font-mono">{next.cadastral_number}</span>.{' '}
      <Button variant="outline" type="button" onClick={async () => {
        try { await navigator.clipboard.writeText(next.cadastral_number); setCopied(true); setCopyError(false) }
        catch { setCopyError(true) }
      }}>{copied ? 'Скопировано' : 'Скопировать'}</Button>
    </p>
    {copyError && <p role="alert">Не удалось скопировать автоматически. Выделите и скопируйте номер выше.</p>}
    <p>Если выписка уже есть, загрузите файл. Если её нет, закажите на Госуслугах «Выписку из ЕГРН об объекте недвижимости» по этому номеру.</p>
    <p>Выписка нужна, чтобы проверить: {next.reasons.join(', ')}.</p>
    <div className="flex flex-wrap items-center gap-4">
      <Button type="button" disabled={upload.isPending} onClick={() => input.current?.click()}>
        {upload.isPending ? 'Читаем документ…' : 'Загрузить файл'}
      </Button>
      <a className="underline" href="https://www.gosuslugi.ru/600359/1/form" target="_blank" rel="noopener noreferrer">Получить на Госуслугах</a>
    </div>
    <p className="text-sm text-muted-foreground">«Запросить сведения из ЕГРН» → «Выписка об объекте недвижимости».</p>
    <p className="text-sm text-muted-foreground">ZIP/XML, до 32 МБ. Проверка сохранена — можно вернуться на эту страницу позже. Подлинность электронной подписи автоматически не проверяется.</p>
    <input ref={input} className="sr-only" type="file" accept=".zip,.xml" aria-label="Файл выписки ЕГРН" onChange={e => {
      const file = e.target.files?.[0]
      if (file) upload.mutate(file)
      e.target.value = ''
    }} />
    {upload.isError && <p role="alert" className="text-destructive">{upload.error.message}</p>}
    {upload.isSuccess && <p role="status">Документ добавлен. Отчёт обновлён.</p>}
  </section>
}
