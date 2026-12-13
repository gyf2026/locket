export interface RecordingClip {
  id: string;
  at: number;
  pcm: ArrayBuffer;
}

interface StoredClip extends RecordingClip {
  pairing: string;
  failure?: number;
}

export const PCM_BYTES_PER_SECOND = 32_000;
const MAX_CLIPS = 60;
const CLIP_LIFETIME_MS = 24 * 60 * 60 * 1000;

function result<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function committed(transaction: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onabort = () => reject(transaction.error || new Error("Recording storage was interrupted"));
  });
}

export async function openRecordingQueue(token: string) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  const pairing = hex(new Uint8Array(digest));
  const opening = indexedDB.open("locket-phone-recordings", 1);
  opening.onupgradeneeded = () => {
    const store = opening.result.createObjectStore("clips", { keyPath: "id" });
    store.createIndex("pairingTime", ["pairing", "at"]);
    store.createIndex("time", "at");
  };
  const db = await result(opening);
  db.onversionchange = () => db.close();
  const range = IDBKeyRange.bound([pairing, 0], [pairing, Number.MAX_SAFE_INTEGER]);
  // Keep the same object store so moving a rejected clip is atomic, including across reloads.
  const failedPairing = "failed:" + pairing;
  const failedRange = IDBKeyRange.bound([failedPairing, 0], [failedPairing, Number.MAX_SAFE_INTEGER]);
  const transaction = db.transaction("clips", "readwrite");
  const expired = transaction.objectStore("clips").index("time")
    .openKeyCursor(IDBKeyRange.upperBound(Date.now() - CLIP_LIFETIME_MS));
  expired.onsuccess = () => {
    const cursor = expired.result;
    if (!cursor) return;
    transaction.objectStore("clips").delete(cursor.primaryKey);
    cursor.continue();
  };
  try {
    await committed(transaction);
  } catch (error) {
    db.close();
    throw error;
  }

  return {
    async add(clip: RecordingClip): Promise<boolean> {
      const tx = db.transaction("clips", "readwrite");
      const done = committed(tx);
      const store = tx.objectStore("clips");
      let added = false;
      const failed = store.index("pairingTime").count(failedRange);
      const count = store.index("pairingTime").count(range);
      count.onsuccess = () => {
        if (count.result + failed.result >= MAX_CLIPS) return;
        store.add({ ...clip, pairing } satisfies StoredClip);
        added = true;
      };
      await done;
      return added;
    },
    count() {
      return result(db.transaction("clips").objectStore("clips").index("pairingTime").count(range));
    },
    async first(): Promise<RecordingClip | undefined> {
      const clips = await result(db.transaction("clips").objectStore("clips").index("pairingTime")
        .getAll(range, 1));
      return clips[0];
    },
    async failed() {
      const rows: StoredClip[] = await result(db.transaction("clips").objectStore("clips")
        .index("pairingTime").getAll(failedRange));
      return rows.map(({ id, at, failure, pcm }) => ({ id, at, failure, seconds: pcm.byteLength / PCM_BYTES_PER_SECOND }));
    },
    async move(id: string, failure?: number) {
      const tx = db.transaction("clips", "readwrite");
      const done = committed(tx);
      const store = tx.objectStore("clips");
      const request = store.get(id);
      request.onsuccess = () => {
        const clip: StoredClip = request.result;
        if (clip?.pairing !== (failure ? pairing : failedPairing)) return;
        store.put({ ...clip, pairing: failure ? failedPairing : pairing, failure });
      };
      await done;
    },
    async download(id: string) {
      const clip: StoredClip = await result(db.transaction("clips").objectStore("clips").get(id));
      if (clip?.pairing !== failedPairing) throw new Error("Missing clip");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(wav(clip.pcm));
      a.download = "locket-" + clip.at + ".wav";
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(a.href), 30_000);
    },
    async remove(id: string, rejected = false): Promise<void> {
      const tx = db.transaction("clips", "readwrite");
      const done = committed(tx);
      const store = tx.objectStore("clips");
      const request = store.get(id);
      request.onsuccess = () => {
        if (request.result?.pairing === (rejected ? failedPairing : pairing)) store.delete(id);
      };
      await done;
    },
    close: () => db.close(),
  };
}

export function hex(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}


// The microphone worklet emits mono 16 kHz signed 16-bit PCM.
export function wav(pcm: ArrayBuffer) {
  const header = new DataView(new ArrayBuffer(44));
  const tag = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) header.setUint8(offset + i, text.charCodeAt(i));
  };
  tag(0, "RIFF");
  header.setUint32(4, 36 + pcm.byteLength, true);
  tag(8, "WAVEfmt ");
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true);
  header.setUint16(22, 1, true);
  header.setUint32(24, 16000, true);
  header.setUint32(28, PCM_BYTES_PER_SECOND, true);
  header.setUint16(32, 2, true);
  header.setUint16(34, 16, true);
  tag(36, "data");
  header.setUint32(40, pcm.byteLength, true);
  return new Blob([header, pcm], { type: "audio/wav" });
}
