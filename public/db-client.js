/* Krikbuzz Live — IndexedDB Offline Persistence Layer */
(function (global) {
  "use strict";

  const DB_NAME = "krikbuzz-live-v2";
  const DB_VERSION = 1;
  let dbPromise = null;

  function openDb() {
    if (!("indexedDB" in global)) return Promise.resolve(null);
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve) => {
      try {
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = (e) => {
          const db = e.target.result;
          if (!db.objectStoreNames.contains("balls")) {
            db.createObjectStore("balls", { keyPath: "seq" });
          }
          if (!db.objectStoreNames.contains("kv")) {
            db.createObjectStore("kv", { keyPath: "key" });
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
    return dbPromise;
  }

  async function putBalls(balls) {
    const db = await openDb();
    if (!db || !Array.isArray(balls) || !balls.length) return;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction(["balls", "kv"], "readwrite");
        const store = tx.objectStore("balls");
        for (const b of balls) {
          if (b && typeof b.seq === "number") store.put(b);
        }
        const latest = balls[balls.length - 1];
        if (latest) {
          tx.objectStore("kv").put({
            key: "snapshot",
            lastSeq: latest.seq,
            lastUpdatedAt: Date.now(),
            latestBall: latest,
          });
        }
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
      } catch {
        resolve(false);
      }
    });
  }

  async function pruneBalls(keepLast = 300) {
    const db = await openDb();
    if (!db) return;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction("balls", "readwrite");
        const store = tx.objectStore("balls");
        const countReq = store.count();
        countReq.onsuccess = () => {
          let toDelete = countReq.result - keepLast;
          if (toDelete <= 0) return resolve(true);
          const cursorReq = store.openCursor();
          cursorReq.onsuccess = (e) => {
            const cur = e.target.result;
            if (cur && toDelete > 0) {
              cur.delete();
              toDelete -= 1;
              cur.continue();
            }
          };
        };
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
      } catch {
        resolve(false);
      }
    });
  }

  async function loadAllBalls(maxCount = 240) {
    const db = await openDb();
    if (!db) return [];
    return new Promise((resolve) => {
      try {
        const tx = db.transaction("balls", "readonly");
        const req = tx.objectStore("balls").getAll();
        req.onsuccess = () => {
          const rows = Array.isArray(req.result) ? req.result : [];
          rows.sort((a, b) => a.seq - b.seq);
          resolve(rows.slice(-maxCount));
        };
        req.onerror = () => resolve([]);
      } catch {
        resolve([]);
      }
    });
  }

  async function setKV(key, value) {
    const db = await openDb();
    if (!db) return;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction("kv", "readwrite");
        tx.objectStore("kv").put({ key, value, updatedAt: Date.now() });
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
      } catch {
        resolve(false);
      }
    });
  }

  async function getKV(key) {
    const db = await openDb();
    if (!db) return null;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction("kv", "readonly");
        const req = tx.objectStore("kv").get(key);
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
  }

  global.KrikbuzzIDB = { putBalls, pruneBalls, loadAllBalls, setKV, getKV };
})(window);
