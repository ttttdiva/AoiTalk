// The album never leaves this browser. Enumerate only keys, not every full-resolution photo.
function openAlbum() {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('aoitalk-companion-album', 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore('photos').createIndex('owner', 'owner');
    };
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
  });
}

async function album<T>(owner: string, mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>) {
  if (!owner.trim()) throw new Error('Missing album owner');
  const db = await openAlbum();
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction('photos', mode);
      const request = run(tx.objectStore('photos'));
      tx.oncomplete = () => resolve(request.result);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

export async function photoIds(owner: string): Promise<string[]> {
  const keys = await album(owner, 'readonly', photos => photos.index('owner').getAllKeys(owner));
  return keys.flatMap(key => Array.isArray(key) && key[0] === owner && typeof key[1] === 'string' ? [key[1]] : []).reverse();
}

export async function latestPhotoId(owner: string): Promise<string | undefined> {
  const cursor = await album(owner, 'readonly', photos => photos.index('owner').openKeyCursor(owner, 'prev'));
  const key = cursor?.primaryKey;
  return Array.isArray(key) && key[0] === owner && typeof key[1] === 'string' ? key[1] : undefined;
}

export async function savePhoto(owner: string, blob: Blob) {
  if (!blob.size || !/^image\/(png|jpeg|webp)$/.test(blob.type)) throw new Error('Invalid photo');
  const id = Date.now() + '-' + crypto.getRandomValues(new Uint32Array(2)).join('-');
  await album(owner, 'readwrite', photos => photos.add({ owner, blob }, [owner, id]));
  return id;
}

export async function readPhoto(owner: string, id: string): Promise<Blob> {
  const photo = await album(owner, 'readonly', photos => photos.get([owner, id]));
  if (photo?.owner !== owner || !(photo.blob instanceof Blob)) throw new Error('Missing photo');
  return photo.blob;
}

export function removePhoto(owner: string, id: string) {
  return album(owner, 'readwrite', photos => photos.delete([owner, id]));
}
