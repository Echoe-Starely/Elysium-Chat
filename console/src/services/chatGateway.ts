import {
  isChatModels, isChatState, type ChatConfigRequest, type ChatContactsRequest, type ChatModels, type ChatModelsRequest, type ChatPersona,
  type ChatLibraryUpload, type ChatRules, type ChatSendRequest, type ChatState,
} from "@elysium/os-contracts";
import { GatewayHttpError } from "./authGateway";
import { isChatBalance, type ChatBalance } from "@elysium/os-contracts";

export type ChatAction = "login" | "refresh" | "refresh-qr" | "sync" | "verify" | "enable" | "pause" | "stop-environment";
export type PersonaMode = "shared" | "separate";
export type AppPersona = ChatPersona & { mode?: PersonaMode };

function isAppState(value: unknown): value is ChatState {
  if (!isChatState(value)) return false;
  const { mode }: AppPersona = value.persona;
  return mode === undefined || mode === "shared" || mode === "separate";
}

export interface ChatGateway {
  balance(): Promise<ChatBalance>;
  clearKey(): Promise<ChatState>;
  readState(): Promise<ChatState>;
  action(action: ChatAction): Promise<ChatState>;
  listModels(request: ChatModelsRequest): Promise<ChatModels>;
  saveConfig(config: ChatConfigRequest): Promise<ChatState>;
  savePersona(persona: AppPersona): Promise<ChatState>;
  saveRules(rules: ChatRules): Promise<ChatState>;
  saveContacts(contacts: ChatContactsRequest): Promise<ChatState>;
  send(message: ChatSendRequest): Promise<ChatState>;
  addAsset(asset: ChatLibraryUpload): Promise<ChatState>;
  removeAsset(accountId: string, id: string): Promise<ChatState>;
}

export class ChatRequestError extends GatewayHttpError {
  constructor(message: string, status: number, code: string | null, readonly state?: ChatState) {
    super(message, status, code);
  }
}

interface ChatTransportOptions {
  fetcher?: typeof fetch;
  csrfTokenProvider: () => string | null;
}

export function createChatRequest(options: ChatTransportOptions) {
  const fetcher = options.fetcher ?? fetch;
  async function request<T>(path: string, body: unknown, validate: (data: unknown) => data is T): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" };
    if (body !== undefined) {
      const token = options.csrfTokenProvider();
      if (!token) throw new ChatRequestError("请重新登录 Elysium OS", 401, "authentication_required");
      headers["X-Elysium-CSRF"] = token;
      headers["Content-Type"] = "application/json";
    }
    const response = await fetcher("/api/v1/chat" + path, {
      method: body === undefined ? "GET" : "POST", headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin", cache: "no-store",
      signal: AbortSignal.timeout(path === "/website" ? 125_000 : body === undefined ? 15_000 : 60_000),
    });
    const payload: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = payload && typeof payload === "object" ? payload as Record<string, unknown> : {};
      throw new ChatRequestError(
        typeof detail.message === "string" ? detail.message : `Chat 服务暂时无法完成操作（${response.status}）`,
        response.status, typeof detail.error === "string" ? detail.error : null,
        isAppState(detail.state) ? detail.state : undefined,
      );
    }
    if (!validate(payload)) throw new Error("Chat 服务返回的数据格式不兼容，请检查系统版本");
    return payload;
  }
  return request;
}

export function createChatGateway(options: ChatTransportOptions): ChatGateway {
  const request = createChatRequest(options);
  const state = (path = "", body?: unknown) => request(path, body, isAppState);
  return {
    readState: () => state(),
    balance: () => request("/balance", {}, isChatBalance),
    clearKey: () => state("/clear-key", {}),
    action: action => state("/actions/" + action, {}),
    listModels: data => request("/models", data, isChatModels),
    saveConfig: config => state("/config", config),
    savePersona: persona => state("/persona", persona),
    saveRules: rules => state("/rules", rules),
    saveContacts: contacts => state("/contacts", contacts),
    send: message => state(message.attachment ? "/actions/send-media" : "/actions/send", message),
    addAsset: asset => state("/actions/library-add", asset),
    removeAsset: (accountId, id) => state("/actions/library-remove", { accountId, id }),
  };
}
