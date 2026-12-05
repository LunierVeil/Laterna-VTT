import { useEffect, useRef, useState } from "react";
import { clearCampaignContext } from "../../../shared/api/campaign-context";
import { Dialog } from "../../../shared/ui/Dialog/Dialog";
import { TextField } from "../../../shared/ui/TextField/TextField";

type Catalog = {active_campaign_id: string; generation: number; campaigns: {id: string; name: string}[]};

/** Owner authority never becomes a gameplay role or a reusable game login. */
export function CampaignManager({open, onClose}: {open: boolean; onClose: () => void}) {
  const [csrf, setCsrf] = useState<string | null>(null);
  const ownerNonce = useRef<string | null>(null);
  const acceptOwner = (nonce: string | null) => {ownerNonce.current = nonce; setCsrf(nonce);};
  const close = () => {setKey(""); setPassword(""); setCatalog(null); acceptOwner(null); onClose();};
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [gmName, setGmName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [target, setTarget] = useState<string | null>(null);

  async function call(url: string, nonce: string | null, body?: unknown, pair?: Catalog) {
    const headers: Record<string, string> = {"Content-Type": "application/json", "X-Laterna-Request": "1"};
    if (nonce) headers["X-Laterna-CSRF"] = nonce;
    if (pair) {
      headers["X-Laterna-Campaign-Id"] = pair.active_campaign_id;
      headers["X-Laterna-Campaign-Generation"] = String(pair.generation);
    }
    const response = await fetch(url, {method: body === undefined ? "GET" : "POST", headers,
      credentials: "same-origin", cache: "no-store", ...(body === undefined ? {} : {body: JSON.stringify(body)})});
    const data = await response.json();
    if (!response.ok) {
      if (response.status === 401 && ownerNonce.current === nonce) {acceptOwner(null); setCatalog(null);}
      throw new Error(typeof data.detail === "string" ? data.detail : "Не удалось выполнить действие");
    }
    return data;
  }

  useEffect(() => {
    if (!open) return;
    let current = true;
    setError("");
    void (async () => {
      try {
        const session = await call("/api/instance/session", null);
        if (!current) return;
        acceptOwner(session.authenticated ? session.csrf : null);
        if (session.authenticated) {
          const data = await call("/api/campaigns", session.csrf);
          if (current) setCatalog(data);
        } else setCatalog(null);
      } catch (reason) {if (current) setError(String(reason));}
    })();
    return () => {current = false;};
  }, [open]);

  async function action(run: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError("");
    try {await run();} catch (reason) {setError(reason instanceof Error ? reason.message : String(reason));}
    finally {setBusy(false);}
  }

  if (!open) return null;
  return <>
    <Dialog open={open} kind="information" title="Управление кампаниями" pending={busy}
      confirmLabel="Закрыть" onClose={close} onConfirm={close} description={<>
      <p>Владелец выбирает активную кампанию. Для игры в ней нужен отдельный вход.</p>
      {error && <p role="alert">{error}</p>}
      {!csrf ? <form onSubmit={event => {event.preventDefault(); void action(async () => {
        const secret = key; setKey("");
        const session = await call("/api/instance/login", null, {key: secret});
        acceptOwner(session.csrf); setCatalog(await call("/api/campaigns", session.csrf));
      });}}>
        <TextField label="Ключ ГМ для подтверждения владельца" type="password" autoComplete="off" value={key} onChange={event => setKey(event.target.value)} required />
        <button className="btn" disabled={busy}>Подтвердить полномочие</button>
      </form> : <>
        <ul>{catalog?.campaigns.map(campaign => <li key={campaign.id}>
          {campaign.name} {catalog.active_campaign_id === campaign.id ? "— активна" :
            <button className="btn" disabled={busy} onClick={() => setTarget(campaign.id)}>Выбрать</button>}
        </li>)}</ul>
        <h3>Новая кампания</h3>
        <form onSubmit={event => {event.preventDefault(); void action(async () => {
          await call("/api/campaigns", csrf, {name, gm_name: gmName, gm_password: password});
          setName(""); setGmName(""); setPassword(""); setCatalog(await call("/api/campaigns", csrf));
        });}}>
          <TextField label="Название" value={name} onChange={event => setName(event.target.value)} maxLength={200} required />
          <TextField label="Мастер новой кампании" value={gmName} onChange={event => setGmName(event.target.value)} maxLength={100} required />
          <TextField label="Пароль мастера" type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} minLength={8} required />
          <button className="btn" disabled={busy}>Создать кампанию</button>
        </form>
        <button className="btn" disabled={busy} onClick={() => void action(async () => {
          await call("/api/instance/logout", csrf, {}); acceptOwner(null); setCatalog(null);
        })}>Выйти из управления</button>
      </>}
    </>} />
    <Dialog open={target !== null} title="Сменить активную кампанию?" confirmLabel="Переключить"
      description="Текущие подключения закроются. После переключения войдите в выбранную кампанию."
      onClose={() => setTarget(null)} onConfirm={async () => {
        if (!target || !catalog || !csrf) return;
        clearCampaignContext();
        const selected = target; setTarget(null);
        await action(async () => {
          try {await call(`/api/campaigns/${selected}/select`, csrf, {}, catalog);}
          finally {setCatalog(await call("/api/campaigns", csrf));}
        });
      }} />
  </>;
}
