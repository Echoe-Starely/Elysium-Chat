import type { createChatRequest } from "./chatGateway";

export type BiliLogin =
  | { status: "idle" | "expired" | "cancelled" | "reconnecting" }
  | { status: "error"; error?: string }
  | { status: "waiting" | "scanned"; expiresAt: number; challengeId: string; qrDataUrl: string }
  | { status: "authorized"; uid: string };

export interface BiliDiscovery {
  status: "read";
  uid: string;
  items: Array<{ bvid: string; title: string; author: string; url: string }>;
}

export interface BiliMaterial {
  status: "material";
  uid: string;
  bvid: string;
  page: number;
  cid: string;
  title: string;
  url: string;
  language: string;
  cues: Array<{ at: number; end: number; text: string }>;
}

export type BiliCommand = { op: "start" | "status" | "read" } | { op: "cancel"; challengeId: string } |
  { op: "material"; bvid: string; page: number };
const validUid = (uid: unknown) => typeof uid === "string" && /^[1-9]\d{0,19}$/.test(uid);
const validText = (value: unknown, limit: number) => typeof value === "string" &&
  value.trim().length > 0 && Array.from(value).length <= limit && !/\p{Cc}/u.test(value);

export function isBiliLogin(value: unknown): value is BiliLogin {
  if (value === null || typeof value !== "object" || !("status" in value)) return false;
  switch (value.status) {
    case "idle":
    case "expired":
    case "cancelled":
    case "reconnecting":
      return true;
    case "error":
      return !("error" in value) || typeof value.error === "string" && /^[a-z0-9_]{1,64}$/.test(value.error);
    case "waiting":
    case "scanned":
      return "expiresAt" in value && typeof value.expiresAt === "number" &&
        Number.isSafeInteger(value.expiresAt) && value.expiresAt > 0 &&
        "challengeId" in value && typeof value.challengeId === "string" && /^[a-f0-9]{32}$/.test(value.challengeId) &&
        "qrDataUrl" in value && typeof value.qrDataUrl === "string" && value.qrDataUrl.length <= 256 * 1024 &&
        /^data:image\/(?:svg\+xml|png);base64,[A-Za-z0-9+/]+={0,2}$/.test(value.qrDataUrl);
    case "authorized":
      return "uid" in value && validUid(value.uid);
    default:
      return false;
  }
}

export function biliLoginGateway(request: ReturnType<typeof createChatRequest>) {
  return (command: BiliCommand) => request("/bilibili-auth", command, (value): value is BiliDiscovery | BiliLogin | BiliMaterial => {
    if (isBiliLogin(value)) return !(command.op === "read" || command.op === "material") || value.status === "idle" || value.status === "error";
    if (!value || typeof value !== "object") return false;
    if (command.op === "material") {
      const material = value as Partial<BiliMaterial>;
      return material.status === "material" && validUid(material.uid) && validUid(material.cid) &&
        material.bvid === command.bvid && material.page === command.page &&
        material.url === `https://www.bilibili.com/video/${command.bvid}/?p=${command.page}` &&
        validText(material.title, 240) && (material.language === "" || validText(material.language, 32)) &&
        Array.isArray(material.cues) && material.cues.length <= 32 && material.cues.every(cue =>
          cue && Number.isFinite(cue.at) && Number.isFinite(cue.end) && cue.at >= 0 && cue.end >= cue.at && validText(cue.text, 300));
    }
    if (command.op !== "read") return false;
    const result = value as Partial<BiliDiscovery>;
    return result.status === "read" && validUid(result.uid) &&
      Array.isArray(result.items) && result.items.length <= 20 && result.items.every(item =>
        item && typeof item.bvid === "string" && /^BV[A-Za-z0-9]{10}$/.test(item.bvid) &&
        validText(item.title, 240) && validText(item.author, 80) &&
        item.url === `https://www.bilibili.com/video/${item.bvid}/`);
  });
}
