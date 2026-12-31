// 뒤에서 이어 보내는 일꾼(안드로이드). 화면을 끄거나 창을 닫으면 브라우저가 이 코드를 깨워 남은 조각을 보낸다.
// 한 번에 3분쯤, 세 번까지 깨워 준다. 그 안에 다 못 보내면 화면을 다시 열 때 이어진다. 화면이 보내는 중이면 끝날 때까지 기다리기만 한다.
// 사진과 영상 보내기. 화면(index.html)과 뒤에서 도는 일꾼(sw.js)이 같은 코드를 쓴다(build.mjs가 두 곳에 넣는다).
// 고르면 조각으로 미리 보내 두고(put·send), [바로 게시]를 누르면 보낼 일(job)로 적어 두고 끝까지 보낸다(finish).
// 휴대폰 안(IndexedDB)에 원본과 보낸 조각을 적어 두므로, 끊겨도 남은 조각부터 이어 보낸다. 보낸 조각은 job을 적기 전에는 아무 데도 쓰이지 않는다.
const UP = (() => {
  const REPO = "sullab-official/sullab-phone", BRANCH = "jobs", API = "https://api.github.com";  // jobs: 일과 사진만 있는 브랜치(코드와 나눔)
  const PART = 6 * 1024 * 1024;  // 작을수록 끊겼을 때 덜 잃는다. 200MB도 로봇이 받는 40조각 안
  const HOUR = 3600e3, KEEP = 24 * HOUR;  // 한 시간 넘게 못 보낸 것은 묻고 보낸다. 보낸 조각은 하루 동안 다시 쓴다
  const WHO = { name: "uploader", email: "uploader@users.noreply.github.com" };
  const me = { token: "", trouble: "", onLogout: () => {} };  // trouble: 다시 보내는 중인 이유(화면에 바로 알린다)
  const fail = (t, more = {}) => { throw Object.assign(new Error(t), more); };

  // ---------- 휴대폰 안에 적어 두기 (못 쓰는 휴대폰이면 화면이 열린 동안만 기억한다) ----------
  const mem = new Map();
  let db = null;
  const open = () => db || (db = new Promise((ok, no) => {
    const r = indexedDB.open("send", 1);
    r.onupgradeneeded = () => ["file", "part", "job", "kv"].forEach(s => r.result.createObjectStore(s));
    r.onsuccess = () => { r.result.onclose = r.result.onversionchange = () => { r.result.close(); db = null; }; ok(r.result); };
    r.onerror = () => no(r.error);
  }).catch(e => { db = null; throw e; }));
  async function tx(name, mode, act) {
    for (let t = 0; ; t++) {
      try {
        const d = await open();
        return await new Promise((ok, no) => {
          const x = d.transaction(name, mode), q = act(x.objectStore(name));
          x.oncomplete = () => ok(q.result); x.onerror = x.onabort = () => no(x.error || q.error);
        });
      } catch (e) { db = null; if (t || (e && e.name === "QuotaExceededError")) throw e; }  // 아이폰은 화면을 껐다 켜면 연결이 끊겨 있다: 한 번 다시 연다
    }
  }
  const put = async (s, k, v) => { try { await tx(s, "readwrite", o => o.put(v, k)); mem.delete(s + "|" + k); return true; } catch { mem.set(s + "|" + k, v); return false; } };
  const get = async (s, k) => mem.has(s + "|" + k) ? mem.get(s + "|" + k) : tx(s, "readonly", o => o.get(k)).catch(() => undefined);
  const del = async (s, k) => { mem.delete(s + "|" + k); await tx(s, "readwrite", o => o.delete(k)).catch(() => {}); };
  const keys = async s => [...new Set([...await tx(s, "readonly", o => o.getAllKeys()).catch(() => []), ...[...mem.keys()].filter(k => k.startsWith(s + "|")).map(k => k.slice(s.length + 1))])];
  // 화면과 일꾼, 또는 창 두 개가 같은 일을 함께 하지 않게. 창이 닫히면 저절로 풀려 기다리던 쪽이 이어받는다
  const lock = (name, act) => globalThis.navigator && navigator.locks ? navigator.locks.request(name, act) : act();

  // ---------- GitHub ----------
  const live = new Set();  // 보내는 중인 요청
  async function gh(method, path, body, raw, signal) {
    let r, late = false;
    const c = new AbortController(), t = setTimeout(() => { late = true; c.abort(); }, 180e3), cut = () => c.abort();
    if (signal) signal.aborted ? c.abort() : signal.addEventListener("abort", cut);
    if (method === "POST") live.add(c);
    try {
      r = await fetch(`${API}/repos/${REPO}${path}`, { method, body: body instanceof Blob ? body : body && JSON.stringify(body), cache: "no-store", signal: c.signal,
        headers: { authorization: `Bearer ${me.token}`, accept: raw ? "application/vnd.github.raw" : "application/vnd.github+json" } });
      if (r.status === 401) { me.onLogout(); fail("다시 로그인해 주세요.", { login: true }); }
      if (r.status === 404 && method === "GET") return null;
      if (r.status === 429 || (r.status === 403 && (r.headers.get("x-ratelimit-remaining") === "0" || r.headers.get("retry-after")))) fail("요청이 너무 많아요. 몇 분 뒤에 다시 해 주세요.", { again: true });
      if (r.status === 409 || r.status === 422) fail("저장소가 바빠요. 잠시 뒤 다시 보내 주세요.", { again: true, busy: true, lost: r.status === 422 && path === "/git/trees" });
      if (!r.ok) fail(r.status === 403 ? "저장소 연결이 끊겼어요. 담당자에게 알려 주세요." : "저장소에 문제가 있어요. 잠시 뒤 다시 해 주세요.", { again: r.status >= 500 });
      return raw ? r : r.status === 204 ? {} : await r.json();
    } catch (e) {
      if (e.again !== undefined || e.login) throw e;
      fail(signal && signal.aborted ? "뺐어요." : "인터넷 연결을 확인해 주세요.", { again: !(signal && signal.aborted), late });
    } finally { clearTimeout(t); live.delete(c); if (signal) signal.removeEventListener("abort", cut); }
  }
  const nap = ms => new Promise(r => setTimeout(r, ms));
  async function blob(content, encoding, signal) {  // content가 Blob이면 이미 만든 요청 내용(body64)
     // 끊기면 그 조각만 다시 보낸다
    for (let t = 0; ; t++) {
      try { const s = (await gh("POST", "/git/blobs", content instanceof Blob ? content : { content, encoding }, false, signal)).sha; me.trouble = ""; return s; }
      catch (e) { if (e.again) me.trouble = e.message; if (t >= 3 || !e.again) throw e; await nap(2000 * (t + 1)); }
    }
  }
  async function commit(files) {  // 파일 여러 개를 커밋 하나로. 내용이 "sha"면 이미 보낸 것
    const tree = files.map(([path, content, enc]) => ({ path, mode: "100644", type: "blob", [enc === "sha" ? "sha" : "content"]: content }));  // 글은 따로 올리지 않고 함께 넣는다
    for (let n = 0; n < 5; n++) {  // 로봇이 그사이 저장했으면 새 끝에 다시 붙인다
      const top = (await gh("GET", `/branches/${BRANCH}`)).commit, head = top.sha, base = top.commit.tree.sha;
      const t = (await gh("POST", "/git/trees", { base_tree: base, tree })).sha;
      const c = (await gh("POST", "/git/commits", { message: "phone job", tree: t, parents: [head], author: WHO, committer: WHO })).sha;
      try { await gh("PATCH", `/git/refs/heads/${BRANCH}`, { sha: c }); return; } catch (e) { if (!e.busy) throw e; }
      await nap(800 * (n + 1));
    }
    fail("저장소가 바빠요. 잠시 뒤 다시 보내 주세요.", { again: true });
  }
  let main = "";  // 로봇 코드가 있는 브랜치 이름. 고르는 동안 미리 알아 둔다(warm)
  const warm = async () => main || (main = (await gh("GET", "")).default_branch);
  async function wake(id, act = "", deco = false, reel = false) {
    await gh("POST", "/actions/workflows/phone.yml/dispatches", { ref: await warm(), inputs: { job: id, act, deco: deco ? "1" : "", reel: reel ? "1" : "" } });
  }

  // ---------- 조각 보내기 ----------
  const read64 = b => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.slice(r.result.indexOf(",") + 1)); r.onerror = () => no(Object.assign(new Error("파일을 읽지 못했어요. 다시 골라 주세요."), { again: false })); r.readAsDataURL(b); });
  const BIT = 768 * 1024;  // 3의 배수라야 이어 붙일 수 있다
  async function body64(b) {  // 잘게 나눠 바꾼다: 한꺼번에 하면 느린 휴대폰은 화면이 멈춘다
    const out = ['{"encoding":"base64","content":"'];
    for (let i = 0; i < b.size; i += BIT) out.push(await read64(b.slice(i, i + BIT)));
    return new Blob([...out, '"}']);
  }
  const count = size => Math.max(1, Math.ceil(size / PART));
  const have = async k => { const x = await get("part", k); return x && Date.now() - x.at < KEEP ? x.sha : ""; };
  async function done(fid, size) { const n = count(size); let b = 0; for (let p = 0; p < n; p++) if (await have(`${fid}/${p}`)) b += p < n - 1 ? PART : size - p * PART; return b; }
  // 파일 하나를 두 조각씩 나란히 보내고 조각 번호(sha)를 돌려준다. 이미 보낸 조각은 건너뛴다
  async function send(fid, size, file, signal, say = () => {}) {
    const n = count(size), out = []; let next = 0, src = file;
    const work = async () => {
      while (next < n) {
        const p = next++, k = `${fid}/${p}`;
        out[p] = await lock("part:" + k, async () => {
          const old = await have(k); if (old) return old;
          if (signal && signal.aborted) fail("뺐어요.", { again: false });
          src = src || await get("file", fid);
          if (!src) fail("파일이 휴대폰에 남아 있지 않아요. 다시 골라 주세요.", { again: false });
          const sha = await blob(await body64(src.slice(p * PART, (p + 1) * PART)), "", signal);
          await put("part", k, { sha, at: Date.now() }); return sha;
        });
        say();
      }
    };
    await Promise.all([work(), work()]);
    return out;
  }

  // ---------- 보낼 일 ----------
  const old = job => Date.now() - job.at > HOUR;
  // 끝까지 보내고 로봇을 깨운다. 어디서 끊겨도 다시 부르면 이어지고, 여러 번 불러도 한 번만 맡긴다. "sent" | "gone"(취소했거나 다른 쪽이 보냄)
  const finish = id => lock("job:" + id, async () => {
    const job = await get("job", id);
    if (!job) return "gone";
    if (old(job)) fail("보내다 멈춘 지 오래됐어요.", { again: false, old: true });
    const files = [], videos = [];
    for (const [i, f] of job.files.entries()) {
      const at = `jobs/${id}/in/${String(i + 1).padStart(2, "0")}`, shas = await send(f.fid, f.size);
      shas.forEach((sha, p) => files.push([job.reel ? `${at}.${String(p).padStart(3, "0")}` : `${at}.jpg`, sha, "sha"]));
      videos.push({ name: f.name, parts: shas.length });
    }
    const r = await lock("last:" + id, async () => {
      const now = await get("job", id);
      if (!now) return "gone";  // 보내는 사이에 취소했다
      if (old(now)) fail("보내다 멈춘 지 오래됐어요.", { again: false, old: true });
      const seen = now.tried ? await gh("GET", `/contents/jobs/${id}/state.json?ref=${BRANCH}`, null, true) : null;  // 지난번에 저장은 됐는데 답을 못 받았을 수 있다
      if (!seen) {
        if (!now.tried) await put("job", id, { ...now, tried: true });
        const sendAll = () => commit([...files,
          [`jobs/${id}/job.json`, JSON.stringify({ ask: job.ask, ...(job.reel ? { reel: true, videos } : { deco: job.deco }), auto: job.auto, at: job.at }), "utf-8"],
          [`jobs/${id}/state.json`, JSON.stringify({ status: "queued", doing: "로봇을 깨우는 중이에요", at: Math.floor(Date.now() / 1000) }), "utf-8"]]);
        try { await sendAll(); }
        catch (e) { if (e.lost) for (const k of await keys("part")) if (job.files.some(f => k.startsWith(f.fid + "/"))) await del("part", k); throw e; }  // 보관된 조각이 저장소에서 사라졌다: 다음에 다시 보낸다
      } else if ((JSON.parse(await seen.text().catch(() => "{}") || "{}").status || "queued") !== "queued") { await del("job", id); return "sent"; }  // 로봇이 이미 시작했다
      await wake(id, "", !!job.deco, !!job.reel);
      await del("job", id);
      return "sent";
    });
    for (const f of job.files) await dropFile(f.fid);
    return r;
  });
  // 아직 안 보낸 일을 거둔다. true: 거뒀다, false: 이미 맡겨졌다
  const drop = id => lock("last:" + id, async () => {
    const job = await get("job", id);
    if (!job) return false;
    if (job.tried && await gh("GET", `/contents/jobs/${id}/state.json?ref=${BRANCH}`, null, true)) return false;
    await del("job", id); return true;
  });
  // 일에 덧붙여 적기. 그사이 다른 쪽이 다 보냈으면 되살리지 않는다(되살리면 두 번 올라간다)
  const amend = (id, more) => lock("last:" + id, async () => { const j = await get("job", id); return !!j && (await put("job", id, { ...j, ...more }), true); });
  const jobs = async () => (await Promise.all((await keys("job")).map(async id => ({ id, ...await get("job", id) })))).filter(j => j.files);
  async function percent(job) {  // 보낸 만큼(%)
    let a = 0, b = 0; for (const f of job.files) { a += await done(f.fid, f.size); b += f.size; }
    return b ? Math.floor(a / b * 100) : 100;
  }
  async function tidy(keep = []) {  // 어느 일에도 안 쓰는 원본과 오래된 조각 기록을 휴대폰에서 지운다
    const used = new Set([...keep, ...(await jobs()).flatMap(j => j.files.map(f => f.fid))]);
    for (const k of await keys("file")) { const at = (await get("kv", "at:" + k)) || 0; if (!used.has(k) && Date.now() - at > 6 * HOUR) { await del("file", k); await del("kv", "at:" + k); } }
    for (const k of await keys("part")) if (!await have(k)) await del("part", k);
  }
  const keepFile = async (fid, b) => { await put("kv", "at:" + fid, Date.now()); return put("file", fid, b); };
  const dropFile = async fid => { if (!(await jobs()).some(j => j.files.some(f => f.fid === fid))) { await del("file", fid); await del("kv", "at:" + fid); } };
  const kick = () => live.forEach(c => c.abort());  // 화면을 껐다 켠 뒤: 멈춰 있는 요청을 끊어 바로 다시 보내게
  return { REPO, BRANCH, API, me, fail, gh, blob, commit, warm, wake, put, get, del, keys, send, done, finish, drop, amend, jobs, percent, tidy, keepFile, dropFile, kick, old };
})();

addEventListener("install", () => skipWaiting());
addEventListener("activate", e => e.waitUntil(clients.claim()));
addEventListener("sync", e => e.waitUntil((async () => {
  UP.me.token = await UP.get("kv", "token") || "";
  if (!UP.me.token) return;
  let bad = null;
  for (const j of await UP.jobs()) if (!UP.old(j)) await UP.finish(j.id).catch(err => { if (err.again) bad = err; });
  if (bad) throw bad;  // 브라우저가 나중에 다시 깨운다
})()));
