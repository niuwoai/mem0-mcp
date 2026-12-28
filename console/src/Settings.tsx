import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { api, Failure, Feedback, Load, useAction, useGet } from './shared'
import { t } from './i18n'

const presets = {
  compatible: ['', ''],
  openai: ['OpenAI', 'https://api.openai.com/v1'],
  ollama: ['Ollama', 'http://host.docker.internal:11434/v1'],
  deepseek: ['DeepSeek', 'https://api.deepseek.com/v1'],
  openrouter: ['OpenRouter', 'https://openrouter.ai/api/v1'],
}
type Slot = 'chat' | 'embedding'
type Provider = { provider: keyof typeof presets; base: string; has_key: boolean; model: string }
type SettingsData = Record<Slot, Provider>
const clean = (base: string) => base.trim().replace(/\/+$/, '')
function Model({ slot, saved }: { slot: Slot; saved: Provider }) {
  const [provider, choose] = useState(saved.provider || 'compatible'),
    [base, address] = useState(saved.base || ''),
    [key, secret] = useState(''),
    [model, select] = useState(saved.model || '')
  const list = useMutation({
    gcTime: 0,
    mutationFn: async () => {
      const { models } = await api<{ models: string[] }>('providers', {
        action: 'list',
        slot,
        provider,
        base: clean(base),
        key: key.trim(),
        model: model.trim(),
      })
      if (!models.length) throw new Failure('no_models')
      return models
    },
  })
  const reset = (url: string) => {
    address(url)
    secret('')
    select('')
    list.reset()
  }
  return (
    <section>
      <h2>{t(slot)}</h2>
      <label>
        {t('provider')}
        <select
          name={slot + '-provider'}
          value={provider}
          onChange={(e) => {
            const name = e.target.value as keyof typeof presets
            choose(name)
            reset(presets[name][1])
          }}
        >
          {Object.entries(presets)
            .filter(([name]) => slot !== 'embedding' || name !== 'deepseek')
            .map(([name, [label]]) => (
              <option key={name} value={name}>
                {label || t('compatible')}
              </option>
            ))}
        </select>
      </label>
      <label>
        {t('base')}
        <input
          type="url"
          required
          name={slot + '-base'}
          value={base}
          onChange={(e) => reset(e.target.value)}
        />
      </label>
      <label>
        {t('key')}
        <input
          type={'pass' + 'word'}
          autoComplete={'new-pass' + 'word'}
          name={slot + '-key'}
          value={key}
          placeholder={t(
            saved.has_key && provider === saved.provider && clean(base) === saved.base
              ? 'saved'
              : provider === 'ollama'
                ? 'optional'
                : 'key',
          )}
          onChange={(e) => {
            secret(e.target.value)
            list.reset()
          }}
        />
      </label>
      <label>
        {t('model')}
        <input
          required
          name={slot + '-model'}
          value={model}
          onChange={(e) => select(e.target.value)}
          placeholder={t('manual')}
        />
      </label>
      <div className="row">
        <select
          aria-label={t('choose')}
          disabled={!list.data}
          value={list.data?.includes(model) ? model : ''}
          onChange={(e) => select(e.target.value)}
        >
          <option value="">{t('choose')}</option>
          {list.data?.map((id) => (
            <option key={id}>{id}</option>
          ))}
        </select>
        <button type="button" disabled={!base || list.isPending} onClick={() => list.mutate()}>
          {t('fetch')}
        </button>
      </div>
      <Feedback result={list} />
      {list.error && <small>{t('manual')}</small>}
    </section>
  )
}
export function Settings() {
  const q = useGet<SettingsData>('providers'),
    save = useAction(),
    [revision, setRevision] = useState(0)
  return (
    <Load q={q}>
      {(saved) => (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            const form = new FormData(e.currentTarget)
            function values(slot: Slot) {
              const get = (name: string) => String(form.get(`${slot}-${name}`)).trim()
              return {
                provider: get('provider'),
                base: clean(get('base')),
                model: get('model'),
                key: get('key'),
              }
            }
            save.mutate(async () => {
              await api('providers', {
                action: 'save',
                chat: values('chat'),
                embedding: values('embedding'),
              })
              await q.refetch()
              setRevision((n) => n + 1)
            })
          }}
        >
          <fieldset disabled={save.isPending}>
            <div className="grid" key={revision}>
              {(['chat', 'embedding'] as const).map((slot) => (
                <Model key={slot} slot={slot} saved={saved[slot]} />
              ))}
            </div>
            <button className="primary">{t('verify')}</button>
          </fieldset>
          <Feedback result={save} />
        </form>
      )}
    </Load>
  )
}
