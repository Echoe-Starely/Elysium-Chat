import { CHAT_IMAGE_BYTES, isChatMediaId, type ChatKind, type ChatMessageSegment } from "@elysium/os-contracts";
import catalogue from "@elysium/os-contracts/qq-faces.json";

const faces: Record<string, { name: string }> = catalogue.faces;
export const chatFaceOptions = Object.entries(faces).map(([value, face]) => ({ value, label: face.name }));

export function mediaPath(accountId: string, kind: ChatKind, targetId: string, id: unknown): string | undefined {
  if (!/^[1-9]\d{0,19}$/.test(accountId) || !/^[1-9]\d{0,19}$/.test(targetId)
      || (kind !== "private" && kind !== "group") || !isChatMediaId(id)) return undefined;
  return `/api/v1/chat/media/${accountId}/${kind}/${targetId}/${id}`;
}

export function mediaLabel(segment: Exclude<ChatMessageSegment, { type: "text" }>): string {
  if (segment.type === "face") {
    return faces[segment.id]?.name || segment.label || `QQ 表情 ${segment.id}`;
  }
  return segment.label || ({ sticker: "表情包", video: "视频预览", image: "图片" }[segment.type]);
}

export async function readChatImage(file: Blob): Promise<string> {
  if (!file.size || file.size > CHAT_IMAGE_BYTES) throw new Error("请选择一张不超过 4 MiB 的图片");
  const header = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  const starts = (...signature: number[]) => signature.every((byte, i) => header[i] === byte);
  const ascii = String.fromCharCode(...header);
  let mime: string;
  if (starts(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a)) mime = "image/png";
  else if (starts(0xff, 0xd8, 0xff)) mime = "image/jpeg";
  else if (ascii.startsWith("GIF87a") || ascii.startsWith("GIF89a")) mime = "image/gif";
  else if (ascii.startsWith("RIFF") && ascii.slice(8, 12) === "WEBP") mime = "image/webp";
  else throw new Error("请选择 PNG、JPEG、GIF 或 WebP 图片");
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reader.onabort = () => reject(new Error("无法读取所选图片，请重新选择"));
    reader.readAsDataURL(file.slice(0, file.size, mime));
  });
}
