import { createSHA256, type IHasher } from "hash-wasm";

/**
 * Incremental SHA-256 over caller-chosen chunks. The digest state lives in WASM
 * (a few hundred bytes), so memory stays bounded regardless of stream length.
 * Each instance hashes exactly one stream: create a fresh one per pass.
 */
export type StreamHash = {
  update: (bytes: Uint8Array) => void;
  digestHex: () => string;
};

export async function createSha256(): Promise<StreamHash> {
  const hasher: IHasher = await createSHA256();
  hasher.init();
  return {
    update: bytes => hasher.update(bytes),
    digestHex: () => hasher.digest("hex"),
  };
}
