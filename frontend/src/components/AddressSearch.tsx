import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { apiFetch } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

type Candidate = { address: string; cadastral_number: string; gar_id: string; source: { url: string; date: string } }
type Results = { candidates: Candidate[]; truncated: boolean; message: string }

export function AddressSearch({ onChoose, disabled }: { onChoose: (number: string) => void; disabled: boolean }) {
  const [address, setAddress] = useState('')
  const search = useMutation({
    mutationFn: (value: string) => apiFetch<Results>(`/parcels/search?address=${encodeURIComponent(value)}`),
    onSuccess: result => {
      if (!result.truncated && result.candidates.length === 1) onChoose(result.candidates[0].cadastral_number)
    },
  })
  const find = () => { if (address.trim().length >= 3 && !disabled && !search.isPending) search.mutate(address.trim()) }
  return <section className="space-y-3 border-b pb-5" aria-labelledby="address-title">
    <h2 id="address-title" className="text-xl font-semibold">Или найдите участок по адресу</h2>
    <label htmlFor="parcel-address" className="text-sm">Московский адрес земельного участка</label>
    <Input id="parcel-address" value={address} disabled={search.isPending || disabled}
      placeholder="Москва, улица, земельный участок"
      onChange={e => { setAddress(e.target.value); search.reset() }}
      onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); find() } }} />
    <Button type="button" variant="outline" disabled={search.isPending || disabled || address.trim().length < 3} onClick={find}>
      {search.isPending ? 'Ищем…' : 'Найти по адресу'}
    </Button>
    <p className="text-sm text-muted-foreground">Москва, цель — отдельный склад. Поиск только по актуальным земельным участкам ГАР с подтверждённым кадастровым номером.</p>
    {search.isError && <p role="alert">{search.error.message}</p>}
    {search.data && <div aria-live="polite" className="space-y-2">
      <p>{search.data.message}</p>
      {search.data.candidates.length > 1 && <ul className="space-y-2">{search.data.candidates.map(c =>
        <li key={`${c.gar_id}-${c.cadastral_number}`} className="rounded-lg border p-3">
          <p>{c.address}</p><p className="font-mono">{c.cadastral_number}</p>
          <a className="text-sm underline" href={c.source.url} target="_blank" rel="noreferrer">ГАР ФНС, выгрузка от {c.source.date}</a>{' '}
          <Button type="button" variant="outline" disabled={disabled} onClick={() => onChoose(c.cadastral_number)}>Проверить этот участок</Button>
        </li>)}</ul>}
    </div>}
  </section>
}
