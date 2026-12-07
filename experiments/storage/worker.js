// Isolated storage experiment. One writer, one bounded input buffer per request.
async function sha256(bytes) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, b => b.toString(16).padStart(2, "0")).join("");
}

async function saveJournal(dir, numbers) {
  const file = await dir.getFileHandle("journal", {create:true});
  const stream = await file.createWritable();
  await stream.write(JSON.stringify([...numbers]));
  await stream.close();
}

async function run({mode, batch, key, handle, continuing}) {
  const started = performance.now();
  const seconds = () => ((performance.now() - started) / 1000).toFixed(3);
  const {blockSize, hashes, size} = await (await fetch("/manifest")).json();
  if (batch >= hashes.length || hashes.length % batch) throw Error("Invalid batch size");
  const dir = await (await navigator.storage.getDirectory()).getDirectoryHandle(key, {create:!continuing});
  const storage = mode === "direct" ? handle : await dir.getFileHandle("payload", {create:!continuing});
  let committed = new Set();
  if (continuing) {
    const journal = await (await dir.getFileHandle("journal")).getFile();
    committed = new Set(JSON.parse(await journal.text()));
    if (committed.size !== batch) throw Error("Unexpected checkpoint size");
    const snapshot = await storage.getFile();
    for (const id of committed) {
      const bytes = await snapshot.slice(id*blockSize, (id+1)*blockSize).arrayBuffer();
      if (await sha256(bytes) !== hashes[id]) throw Error("Lost confirmed block " + id);
    }
    postMessage("Проверены блоки " + [...committed].join(", "));
  }
  const order = Array.from(hashes, (_, i) => (37*i) % hashes.length);
  const missing = order.filter(id => !committed.has(id));
  const sync = mode === "opfs" ? await storage.createSyncAccessHandle() : null;
  try {
    for (let first = 0; first < missing.length; first += batch) {
      const group = missing.slice(first, first+batch);
      const stream = sync ? null : await storage.createWritable({keepExistingData:true});
      for (const id of group) {
        const offset = id * blockSize;
        const range = offset + "-" + (offset+blockSize-1);
        const response = await fetch("/source", {headers:{Range:"bytes="+range}});
        if (response.status !== 206 || response.headers.get("Content-Range") !== "bytes "+range+"/"+size)
          throw Error("Unexpected range " + id);
        const bytes = new Uint8Array(await response.arrayBuffer());
        if (bytes.length !== blockSize || await sha256(bytes) !== hashes[id]) throw Error("Invalid input " + id);
        const interrupt = !continuing && first === batch;
        const part = interrupt ? bytes.subarray(0, blockSize/2) : bytes;
        if (sync) {
          if (sync.write(part, {at:offset}) !== part.length) throw Error("Short write " + id);
        } else {
          await stream.write({type:"write", position:offset, data:part});
        }
        if (interrupt) {
          postMessage("Закройте вкладку. Записана половина блока " + id + ". Подтверждены " + [...committed].join(", ") + ". Секунд: " + seconds());
          await new Promise(() => {});
        }
      }
      if (sync) sync.flush();
      else await stream.close();
      for (const id of group) committed.add(id);
      await saveJournal(dir, committed);
      postMessage("Подтверждено " + committed.size + "/" + hashes.length);
    }
  } finally { sync?.close(); }
  if (mode === "opfs") {
    const snapshot = await storage.getFile();
    await snapshot.stream().pipeTo(await handle.createWritable());
  }
  if ((await handle.getFile()).size !== size) throw Error("Incorrect final size");
  postMessage("Файл сохранён. Секунд со входа: " + seconds() + ". Проверьте SHA-256 в выбранном каталоге.");
}
self.onmessage = event => run(event.data).catch(error => postMessage("Ошибка: " + error));
