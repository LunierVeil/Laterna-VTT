import { useEffect, useRef, useState } from "react";
import {
  isSrdArchive,
  isSrdCatalog,
  type SrdCatalog,
  type SrdLocation,
  type SrdManifest,
  type SrdStatblock,
} from "../model/bestiary";
import { safeHttps } from "./legacy/CharacterSheetView";
import { Dialog } from "../../../shared/ui/Dialog/Dialog";
import { TextField } from "../../../shared/ui/TextField/TextField";
import { Button } from "../../../shared/ui/Button/Button";
import "./SrdBestiary.css";

function Statblock({ data: s }: { data: SrdStatblock }) {
  return <article aria-label={`Statblock: ${s.name}`}>
    <h3>{s.name}</h3>
    <p>{s.size} {s.creature_type}, {s.alignment}</p>
    <p>Armor Class {s.armor_class} {s.armor_class_details}</p>
    <p>Hit Points {s.hit_points} ({s.hit_dice})</p><p>Speed {s.movement}</p>
    <p>{Object.entries(s.abilities).map(([key, a]) => `${key.toUpperCase()} ${a.score} (${a.modifier >= 0 ? '+' : ''}${a.modifier})`).join(' · ')}</p>
    {s.saving_throws.length > 0 && <p>Saving Throws {s.saving_throws.map(a => `${a.name} ${a.bonus >= 0 ? '+' : ''}${a.bonus}`).join(', ')}</p>}
    {s.skills.length > 0 && <p>Skills {s.skills.map(a => `${a.name} ${a.bonus >= 0 ? '+' : ''}${a.bonus}`).join(', ')}</p>}
    {([
      ['Damage Vulnerabilities', s.damage_vulnerabilities], ['Damage Resistances', s.damage_resistances],
      ['Damage Immunities', s.damage_immunities], ['Condition Immunities', s.condition_immunities],
      ['Senses', s.senses], ['Languages', s.languages],
    ] as const).map(([label, value]) => value && <p key={label}>{label}: {value}</p>)}
    <p>Challenge {s.challenge_rating} ({s.xp} XP)</p>
    {([
      ['Traits', s.traits], ['Actions', s.actions], ['Bonus Actions', s.bonus_actions],
      ['Reactions', s.reactions], ['Legendary Actions', s.legendary_actions],
    ] as const).map(([label, cards]) => cards.length > 0 && <section key={label}>
      <h4>{label}</h4>{label === 'Legendary Actions' && <p>{s.legendary_intro}</p>}
      {cards.map((c, i) => <div key={i}><b>{c.label}</b><p className="srd-rule-text">{c.text}</p></div>)}
    </section>)}
    {s.source_note && <p>{s.source_note}</p>}
  </article>;
}

function Source({ manifest: m, location: p, version }: { manifest: SrdManifest; location: SrdLocation; version: number }) {
  const docHref = safeHttps(`${m.document_url}#page=${p.first_page}`);
  const licenseHref = safeHttps(m.license_url);
  return <section aria-label="Происхождение SRD">
    <h4>Источник и лицензия</h4>
    <p>{docHref ? <a href={docHref} target="_blank" rel="noreferrer">{m.title}, стр. {p.first_page}–{p.last_page}</a> : `${m.title}, стр. ${p.first_page}–${p.last_page}`} · EN · 2014</p>
    <p>{m.attribution}</p>
    <p>{licenseHref ? <a href={licenseHref} target="_blank" rel="noreferrer">{m.license}</a> : m.license}</p>
    <p>{m.changes}</p><p>Версия каталога: {version}</p>
    <details><summary>Сверка источника</summary><p>SHA-256: {m.document_sha256}</p><p>Последняя строка: {p.last_line}</p></details>
  </section>;
}

export function SrdArchiveButton({ archive }: { archive: unknown }) {
  const [open, setOpen] = useState(false);
  const valid = isSrdArchive(archive) ? archive : null;
  return <><button className="tool" onClick={() => setOpen(true)}>Исходник SRD 5.1</button>
    <Dialog open={open} kind="information" title="Исходник SRD 5.1" confirmLabel="Закрыть" onConfirm={() => setOpen(false)} onClose={() => setOpen(false)}
      description={open ? (valid ? <><p>Исходник при создании копии. Ваши правки сохраняются в листе.</p>
        <Statblock data={valid.snapshot.statblock} />
        <Source manifest={valid.manifest} location={valid.snapshot.origin.provenance} version={valid.catalog_schema_version} />
      </> : <p role="alert">Исходник SRD повреждён или несовместим с текущей версией каталога. Сохранённые данные листа не изменены и доступны для редактирования.</p>) : null} />
  </>;
}

export function SrdBestiary({
  onCreate,
  loadBestiary,
  resetKey,
}: {
  onCreate: (templateId: string) => void;
  loadBestiary: (signal: AbortSignal) => Promise<unknown>;
  resetKey: number;
}) {
  const [open, setOpen] = useState(false);
  const [catalog, setCatalog] = useState<SrdCatalog>();
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState('');
  const [attempt, setAttempt] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const lastResetRef = useRef(resetKey);

  useEffect(() => {
    if (lastResetRef.current === resetKey) return;
    lastResetRef.current = resetKey;
    abortRef.current?.abort();
    abortRef.current = null;
    setOpen(false);
    setCatalog(undefined);
    setError('');
    setQuery('');
    setSelected('');
  }, [resetKey]);

  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    abortRef.current = abort;
    setCatalog(undefined); setError('');
    void loadBestiary(abort.signal).then(data => {
      if (abort.signal.aborted) return;
      if (!isSrdCatalog(data)) {
        setError('Получен некорректный формат бестиария.');
        return;
      }
      setCatalog(data);
    }).catch(reason => {
      if (!abort.signal.aborted) setError(reason instanceof Error ? reason.message : 'Не удалось открыть бестиарий');
    });
    return () => {
      abort.abort();
      if (abortRef.current === abort) abortRef.current = null;
    };
  }, [open, attempt, loadBestiary]);

  const term = query.trim().toLowerCase();
  const filtered = catalog ? catalog.templates.filter(t => t.statblock.name.toLowerCase().includes(term)) : [];
  const chosen = filtered.find(t => t.id === selected);

  return <><button className="tool" onClick={() => {setQuery(''); setSelected(''); setOpen(true);}}>Бестиарий SRD 5.1</button>
    <Dialog open={open} kind="information" title="Бестиарий SRD 5.1" confirmLabel="Закрыть" onConfirm={() => setOpen(false)} onClose={() => setOpen(false)}
      description={<>
        {error ? <><p role="alert">{error}</p><Button onClick={() => setAttempt(n => n + 1)}>Повторить</Button></> : !catalog ? <p role="status">Загрузка…</p> : <>
          <p>{catalog.templates.length} существ · SRD 5.1 · EN · D&D 5e 2014</p>
          <TextField label="Поиск по названию" value={query} onChange={event => setQuery(event.target.value)} />
          <ul className="sheet-list srd-catalog-list">{filtered.map(t =>
            <li key={t.id}><Button aria-pressed={selected === t.id} onClick={() => setSelected(t.id)}>{t.statblock.name} · CR {t.statblock.challenge_rating}</Button></li>)}
          </ul>
          {filtered.length === 0 && <p>Ничего не найдено.</p>}
          {chosen && <><Statblock data={chosen.statblock} />
            <Source manifest={catalog.manifest} location={chosen.provenance} version={catalog.manifest.catalog_schema_version} />
            <Button className="srd-create-btn" variant="primary" onClick={() => {onCreate(chosen.id); setOpen(false);}}>Создать копию в кампании</Button>
            <p>Копия откроется в листе. Разместить токен можно отдельно кнопкой «На карту».</p>
          </>}
        </>}
      </>} />
  </>;
}
