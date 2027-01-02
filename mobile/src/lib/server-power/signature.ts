/**
 * 自宅LANの電源エージェントとの署名（HMAC-SHA256）。
 *
 * PC 側の同じ計算は ``src/power_control/protocol.py``。鍵は通信に載せず、要求と応答の
 * 両方を署名することで、別の機器の偽応答を受け付けない。
 */

import * as ExpoCrypto from "expo-crypto";

export const POWER_PROTOCOL_VERSION = 1;
export const POWER_TIME_HEADER = "X-AoiTalk-Power-Time";
export const POWER_NONCE_HEADER = "X-AoiTalk-Power-Nonce";
export const POWER_SIGNATURE_HEADER = "X-AoiTalk-Power-Signature";
const REQUEST_DOMAIN = "aoitalk-power-request:v1";
const RESPONSE_DOMAIN = "aoitalk-power-response:v1";
const SHA256_BLOCK_BYTES = 64;

async function sha256(data: Uint8Array): Promise<Uint8Array> {
  const digest = await ExpoCrypto.digest(
    ExpoCrypto.CryptoDigestAlgorithm.SHA256,
    data as unknown as Parameters<typeof ExpoCrypto.digest>[1],
  );
  return new Uint8Array(digest);
}

function toHex(bytes: Uint8Array): string {
  let result = "";
  for (const byte of bytes) result += byte.toString(16).padStart(2, "0");
  return result;
}

function utf8(value: string): Uint8Array {
  return new TextEncoder().encode(value);
}

function concat(head: Uint8Array, tail: Uint8Array): Uint8Array {
  const merged = new Uint8Array(head.length + tail.length);
  merged.set(head, 0);
  merged.set(tail, head.length);
  return merged;
}

function padded(key: Uint8Array, mask: number): Uint8Array {
  const block = new Uint8Array(SHA256_BLOCK_BYTES);
  block.set(key, 0);
  for (let index = 0; index < block.length; index += 1) block[index] ^= mask;
  return block;
}

export async function hmacSha256Hex(key: string, message: string): Promise<string> {
  let keyBytes = utf8(key);
  if (keyBytes.length > SHA256_BLOCK_BYTES) keyBytes = await sha256(keyBytes);
  const inner = await sha256(concat(padded(keyBytes, 0x36), utf8(message)));
  return toHex(await sha256(concat(padded(keyBytes, 0x5c), inner)));
}

export async function sha256Hex(data: Uint8Array): Promise<string> {
  return toHex(await sha256(data));
}

export interface SignedPowerRequest {
  nonce: string;
  headers: Record<string, string>;
}

export async function signPowerRequest(input: {
  key: string;
  method: string;
  path: string;
  body?: string;
  nowMs?: number;
  nonce?: string;
}): Promise<SignedPowerRequest> {
  const timestamp = String(Math.floor((input.nowMs ?? Date.now()) / 1000));
  const nonce = input.nonce ?? toHex(await ExpoCrypto.getRandomBytesAsync(16));
  const message = [
    REQUEST_DOMAIN,
    input.method.toUpperCase(),
    input.path,
    timestamp,
    nonce,
    await sha256Hex(utf8(input.body ?? "")),
  ].join("\n");
  return {
    nonce,
    headers: {
      [POWER_TIME_HEADER]: timestamp,
      [POWER_NONCE_HEADER]: nonce,
      [POWER_SIGNATURE_HEADER]: await hmacSha256Hex(input.key, message),
    },
  };
}

export async function verifyPowerResponse(input: {
  key: string;
  nonce: string;
  status: number;
  body: Uint8Array;
  signature: string;
}): Promise<boolean> {
  const message = [
    RESPONSE_DOMAIN,
    input.nonce,
    String(Math.trunc(input.status)),
    await sha256Hex(input.body),
  ].join("\n");
  const expected = await hmacSha256Hex(input.key, message);
  if (expected.length !== input.signature.length) return false;
  let difference = 0;
  for (let index = 0; index < expected.length; index += 1) {
    difference |= expected.charCodeAt(index) ^ input.signature.charCodeAt(index);
  }
  return difference === 0;
}
