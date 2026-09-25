// Versioned, bounded transport sizes; no product file-size or output quota.
export const LEGACY_CHUNK_BYTES = 16_384;
export const MAX_CHUNK_BYTES = 65_536;
export const TRANSFER_CAPABILITY = 'daily-transfer-64k-v1';
export const base64Limit = bytes => 4 * Math.ceil(bytes / 3);
export function chunkSize(value = LEGACY_CHUNK_BYTES) {
  if (![LEGACY_CHUNK_BYTES, MAX_CHUNK_BYTES].includes(value))
    throw Object.assign(new Error('DAILY_TRANSFER_SIZE_UNSUPPORTED'), {code:'DAILY_TRANSFER_SIZE_UNSUPPORTED',dailyCode:'DAILY_TRANSFER_SIZE_UNSUPPORTED'});
  return value;
}
export function encodeChunk(bytes, encode = globalThis.btoa) {
  // Avoid a browser-dependent argument-stack limit at larger chunk sizes.
  const parts=[];
  for(let offset=0;offset<bytes.length;offset+=8192)
    parts.push(String.fromCharCode(...bytes.subarray(offset,offset+8192)));
  return encode(parts.join(''));
}
