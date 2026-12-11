import { campaignContext, campaignEpoch, contextualUrl } from "./campaign-context.ts";
import { uuidV4 } from "../lib/uuid.ts";
import type { ServerMessage } from "./protocol";

type Listener = (msg: ServerMessage) => void;

const MAX_PENDING_CHARACTER_EDITS = 64;

interface Pending {
  revert: () => void;
}

/**
 * Клиент протокола.
 *
 * Отвечает за три вещи, которые легко сделать неправильно:
 *  - дедупликация по seq (повтор игнорируем, разрыв -> перезапрос снапшота)
 *  - оптимистичные изменения с откатом по ошибке
 *  - переподключение с новым снапшотом, а не с продолжением с места обрыва
 */
export class SceneSocket {
  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private disconnectListeners = new Set<(code?: number) => void>();
  get sequence() { return this.lastSeq; }
  onDisconnect(listener: (code?: number) => void) {this.disconnectListeners.add(listener); return () => {this.disconnectListeners.delete(listener);};}
  private pending = new Map<string, Pending>();
  private lastSeq = -1;
  private closedByUs = false;
  private retry = 0;
  private watchdog: ReturnType<typeof setInterval> | undefined;
  private lastMessage = 0;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;

  private boundEpoch = campaignEpoch();
  private boundContext = campaignContext();
  private sceneId: string;
  constructor(sceneId: string) { this.sceneId = sceneId; }

  connect() {
    if (this.boundEpoch !== campaignEpoch()) { this.close(); return; }
    this.closedByUs = false;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    // Кто подключается, сервер узнаёт по cookie сессии. В адресе ничего
    // про пользователя нет: адрес попадает в логи, и его легко подделать.
    const url = contextualUrl(`${proto}://${location.host}/ws/scene/${this.sceneId}`);
    const ws = new WebSocket(url);
    this.ws = ws;

    ws.onmessage = (e) => {
      if (this.ws !== ws || this.closedByUs || this.boundEpoch !== campaignEpoch()) return;
      this.lastMessage = Date.now();
      const msg = JSON.parse(e.data);
      if (this.boundContext && (msg.type === "snapshot" || msg.type === "campaign") &&
          (msg.campaign_id !== this.boundContext.campaign_id || msg.generation !== this.boundContext.generation)) {
        this.close(); this.emit({type: "auth_required"}); return;
      }
      if (msg.type === "tokens_refresh") { void this.resync(); return; }
      if (msg.type !== "heartbeat") void this.onMessage(msg);
    };
    ws.onopen = () => {
      this.retry = 0;
      this.lastMessage = Date.now();
      clearInterval(this.watchdog);
      this.watchdog = setInterval(() => {
        if (Date.now() - this.lastMessage > 45000) ws.close();
      }, 5000);
    };
    ws.onclose = (ev?: { code?: number }) => {
      if (this.ws !== ws) return;
      clearInterval(this.watchdog);
      if (this.closedByUs || this.boundEpoch !== campaignEpoch()) {this.pending.clear(); return;}
      // Все неподтверждённые изменения откатываем: после обрыва мы не
      // знаем, дошли они или нет. Снапшот при переподключении всё равно
      // перезатрёт состояние.
      this.revertAll();
      for (const listener of this.disconnectListeners) listener(ev?.code);
      this.retry += 1;
      this.retryTimer = setTimeout(() => this.connect(), Math.min(1000 * this.retry, 8000));
    };
  }

  close() {
    // Сервер мог закрыть сокет чуть раньше нас (сцену скрыли) - тогда
    // переподключение уже запланировано, и без этого старый сокет
    // через секунду ожил бы и полез в старую сцену.
    clearTimeout(this.retryTimer);
    clearInterval(this.watchdog);
    this.closedByUs = true;
    this.pending.clear();
    for (const listener of this.disconnectListeners) listener();
    this.ws?.close();
  }

  on(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private emit(msg: ServerMessage) {
    for (const l of this.listeners) l(msg);
  }

  private revertAll() {
    for (const p of this.pending.values()) p.revert();
    this.pending.clear();
  }

  private async onMessage(msg: ServerMessage) {
    if (msg.type === "token_preview") {
      if (msg.end || msg.base_seq === this.lastSeq) this.emit(msg);
      return;
    }
    if (msg.type === "snapshot") {
      this.lastSeq = msg.seq;
      this.revertAll();
      this.emit(msg);
      return;
    }

    if (msg.type === "error") {
      if (msg.cmd_id) {
        this.pending.get(msg.cmd_id)?.revert();
        this.pending.delete(msg.cmd_id);
      }
      this.emit(msg);
      return;
    }

    // Чат и список сцен общие на кампанию и идут мимо seq сцены.
    if (msg.type === "auth_required") {
      // Без сессии переподключаться бессмысленно - сервер ответит тем же.
      this.closedByUs = true;
      this.emit(msg);
      return;
    }

    if (
      msg.type === "presence" ||
      msg.type === "chat" ||
      msg.type === "permissions.updated" || msg.type === "campaign" ||
      msg.type === "reply" ||
      msg.type === "character" ||
      msg.type === "character_deleted" ||
      msg.type === "character_revoked" ||
      msg.type === "ping"
    ) {
      this.emit(msg);
      return;
    }

    // event
    if (msg.seq <= this.lastSeq) return; // повтор, уже применяли

    if (msg.seq > this.lastSeq + 1) {
      // Разрыв в нумерации: мы что-то пропустили. Чинить догоном событий
      // некорректно, проще честно перезапросить состояние целиком.
      await this.resync();
      return;
    }

    this.lastSeq = msg.seq;
    if (msg.cmd_id) this.pending.delete(msg.cmd_id);
    this.emit(msg);
  }

  /** Read-only recovery; pending commands are reverted, never replayed. */
  async resync() {
    this.ws?.close();
  }

  /** Whether the underlying WebSocket is currently open and able to send commands. */
  isOpen(): boolean {
    return !this.closedByUs && this.boundEpoch === campaignEpoch() && this.ws?.readyState === WebSocket.OPEN;
  }

  /**
   * Отправить команду. optimistic.apply выполняется сразу,
   * optimistic.revert - если сервер ответил ошибкой или связь порвалась.
   */
  send(
    name: string,
    payload: Record<string, unknown>,
    optimistic?: { apply: () => void; revert: () => void },
  ): string {
    if (this.closedByUs || this.boundEpoch !== campaignEpoch()) return "";
    let id: string;
    try { id = uuidV4(); }
    catch (error) {
      this.emit({type: "error", cmd_id: null, message: String(error)});
      return "";
    }
    if (this.ws?.readyState !== WebSocket.OPEN) return id;
    // Character DTOs have no command ID. Never treat an unrelated projection
    // as acceptance: keep rejection callbacks until an authoritative reset,
    // bounding them with the existing authorized resync (without replay).
    if (optimistic && name === "character.update" && this.pending.size >= MAX_PENDING_CHARACTER_EDITS) {
      void this.resync();
      return "";
    }
    if (optimistic) {
      optimistic.apply();
      this.pending.set(id, { revert: optimistic.revert });
    }
    this.ws?.send(JSON.stringify({ type: "cmd", id, name, payload }));
    return id;
  }
}
