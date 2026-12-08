/* 디스크 꺼내기 - 화면 동작 */
"use strict";

// ---------------------------------------------------------------- 도구
const $ = (s, r) => (r || document).querySelector(s);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "checked" || k === "disabled" || k === "value") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(9)) {
    if (kid == null || kid === false) continue;
    el.appendChild(typeof kid === "string" || typeof kid === "number" ? document.createTextNode(String(kid)) : kid);
  }
  return el;
}
const fmtSize = (n) => {
  n = Number(n) || 0;
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n >= 100 ? n.toFixed(0) : n.toFixed(1)) + u[i];
};
const pad = (x) => String(x).padStart(2, "0");
const fmtDate = (t) => {
  if (!t) return "";
  const d = new Date(t * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const fmtDur = (s) => {
  s = Math.round(s);
  if (s < 60) return `${s}초`;
  if (s < 3600) return `${Math.floor(s / 60)}분 ${s % 60}초`;
  return `${Math.floor(s / 3600)}시간 ${Math.floor((s % 3600) / 60)}분`;
};
const fsName = (f) => ({ ntfs: "NTFS", exfat: "exFAT", vfat: "FAT32", ext4: "ext4", btrfs: "btrfs", cifs: "공유 폴더", xfs: "xfs", ext3: "ext3", ext2: "ext2" }[f] || f);
const baseName = (p) => p.split("/").filter(Boolean).pop() || "";
const joinPath = (a, b) => (a === "/" ? "" : a.replace(/\/$/, "")) + "/" + b;
const parentPath = (p) => "/" + p.split("/").filter(Boolean).slice(0, -1).join("/");

async function api(url, opts) {
  let res;
  try {
    res = await fetch(url, opts);
  } catch (e) {
    throw new Error("프로그램과 연결이 끊겼어요. 잠시 뒤 다시 시도해 주세요.");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* 그대로 둠 */ }
  if (!res.ok) throw new Error((data && data.error) || "요청을 처리하지 못했어요.");
  return data;
}
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
const q = (o) => Object.entries(o).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");

function toast(msg, err) {
  const t = h("div", { class: "toast" + (err ? " err" : "") }, msg);
  $("#toast-root").appendChild(t);
  setTimeout(() => t.remove(), err ? 6000 : 3200);
}

function openModal(build, wide) {
  const bg = h("div", { class: "modal-bg" });
  const box = h("div", { class: "modal" + (wide ? " wide" : ""), role: "dialog", "aria-modal": "true" });
  bg.appendChild(box);
  const close = () => bg.remove();
  bg.addEventListener("mousedown", (e) => { if (e.target === bg) close(); });
  build(box, close);
  $("#modal-root").appendChild(bg);
  return close;
}

// ---------------------------------------------------------------- 상태
const S = {
  view: "home",
  sources: [],
  scan: { state: "idle", steps: [] },
  devices: [],
  net: [],
  basket: new Map(),
  cur: { src: null, path: "/" },
  list: { entries: [], total: 0, hidden: 0 },
  sort: "name", order: "asc", showMeta: false,
  search: "", results: null,
  copy: { dest: null, destPath: "/", job: null, conflict: "rename", verify: "size", step: 1 },
  jobTimer: null,
  busy: false, autoOpened: false,
  health: { state: "idle", disks: [] },
  sizes: new Map(), cells: new Map(), mq: [],
};
const srcById = (id) => S.sources.find((s) => s.id === id);
const bkey = (it) => it.src + "\u0000" + it.path;

// ---------------------------------------------------------------- 위쪽 단계 표시
function renderTrail() {
  const idx = { home: 0, browse: 1, copy: 2, progress: 2 }[S.view];
  const labels = ["디스크 고르기", "파일 담기", "옮기기"];
  const ol = $("#trail");
  ol.replaceChildren(...labels.map((l, i) =>
    h("li", { class: i === idx ? "on" : i < idx ? "done" : "" }, h("span", { class: "n" }, i < idx ? "✓" : String(i + 1)), l)));
}

function go(view) {
  S.view = view;
  window.scrollTo(0, 0);
  render();
}

function render() {
  renderTrail();
  const app = $("#app");
  app.replaceChildren();
  app.classList.toggle("wide", S.view === "browse");
  if (S.view === "home") renderHome(app);
  else if (S.view === "browse") renderBrowse(app);
  else if (S.view === "copy") renderCopy(app);
  else if (S.view === "progress") renderProgress(app);
  renderTray();
}


// ---------------------------------------------------------------- 디스크 건강 상태
const LEVEL = { ok: ["양호", "chip-lock"], warn: ["주의", "chip-warn"], bad: ["위험", "chip-bad"], unknown: ["확인 불가", ""] };
function healthSection() {
  const H = S.health;
  if (!H || (!H.disks.length && H.state !== "running")) return null;
  const bad = H.disks.filter((d) => d.level === "bad");
  const warn = H.disks.filter((d) => d.level === "warn");
  const running = H.state === "running";
  const head = h("div", { class: "sec-head" }, h("h2", {}, "디스크 건강 상태"),
    running ? h("span", { class: "sub" }, "검사하는 중이에요…") : h("button", { class: "btn btn-link", onclick: async () => { await post("/api/health/refresh"); S.health.state = "running"; render(); } }, "다시 검사"));
  const sec = h("section", { class: "sec" }, head);
  if (!running && bad.length) {
    sec.append(h("div", { class: "warnbox", style: "margin-bottom:16px;border-color:#f3b3b9;background:#fff0f1;color:#a3202c" },
      h("b", {}, `위험한 디스크가 ${bad.length}개 있어요. `), "복사 중에 멈추거나 느려질 수 있어요. 가장 중요한 폴더부터 먼저 옮기고, 이 디스크에는 아무것도 쓰지 마세요."));
  } else if (!running && warn.length) {
    sec.append(h("div", { class: "warnbox", style: "margin-bottom:16px" }, `주의가 필요한 디스크가 ${warn.length}개 있어요. 가능한 빨리 자료를 옮겨 두세요.`));
  }
  const list = h("div", { class: "list" });
  H.disks.forEach((d) => {
    const [label, cls] = LEVEL[d.level] || LEVEL.unknown;
    const metrics = [d.size ? fmtSize(d.size) : null, d.temp != null ? `${d.temp}도` : null, d.hours != null ? `${d.hours.toLocaleString()}시간 사용` : null].filter(Boolean).join(" · ");
    const detail = d.supported ? h("details", { class: "small muted", style: "margin-top:6px" }, h("summary", { style: "cursor:pointer" }, "자세히"),
      h("div", { style: "margin-top:6px;line-height:1.8" },
        `불량 부분을 옮긴 기록: ${d.realloc ?? "-"}건`, h("br"), `읽기가 불안정한 부분: ${d.pending ?? "-"}곳`, h("br"),
        `읽을 수 없는 부분: ${d.uncorrectable ?? "-"}곳`, h("br"), `연결 오류 기록: ${d.crc ?? "-"}건`, h("br"), `제품 번호: ${d.serial || "-"}`)) : null;
    list.append(h("div", { class: "hrow" },
      h("span", { class: "chip " + cls }, label),
      h("div", { style: "min-width:0" },
        h("div", { style: "font-weight:700" }, `${d.model || d.path}`, h("span", { class: "muted", style: "font-weight:500" }, `  ${d.path}`)),
        h("div", { class: "small muted" }, metrics),
        (d.reasons || []).map((r) => h("div", { class: "small", style: d.level === "bad" ? "color:#a3202c" : d.level === "warn" ? "color:var(--warn)" : "color:var(--muted)" }, r)),
        detail)));
  });
  if (running && !H.disks.length) list.append(h("div", { class: "empty" }, "디스크 정보를 읽는 중이에요…"));
  sec.append(list);
  return sec;
}

// ---------------------------------------------------------------- 1. 처음 화면
function usageBar(s) {
  const pct = s.total ? Math.min(100, Math.round((s.used / s.total) * 100)) : 0;
  return h("div", { class: "bar", title: pct + "% 사용" }, h("i", { style: `width:${pct}%` }));
}

function renderHome(app) {
  const scanning = S.scan.state === "running" || S.scan.state === "idle";
  const nas = S.sources.filter((s) => s.kind === "nas" && s.role === "data");
  const bad = S.sources.filter((s) => s.kind === "nas" && s.role === "broken");
  const sys = S.sources.filter((s) => s.kind === "nas" && s.role === "system");
  const dest = S.sources.filter((s) => s.kind === "dest");

  const hero = h("section", { class: "hero" });
  if (scanning) {
    hero.append(h("h1", {}, "디스크를\n읽고 있어요"), h("p", {}, "잠시만 기다려 주세요. 보통 10~30초 걸려요. 원본 디스크에는 아무것도 쓰지 않아요."));
  } else if (nas.length) {
    hero.append(h("h1", {}, "자료를 꺼낼\n디스크를 골라 주세요"), h("p", {}, "연결한 디스크는 읽기 전용이라 파일이 바뀌거나 지워지지 않아요. 안심하고 둘러보세요."));
  } else {
    hero.append(h("h1", {}, "읽을 수 있는 디스크를\n찾지 못했어요"), h("p", {}, "아래 순서대로 확인한 뒤 '다시 찾기'를 눌러 주세요."));
  }
  app.append(hero);

  const notes = (S.scan.notes || []);
  const inactive = notes.filter((n) => n.kind === "inactive_md");
  const lvmFail = notes.filter((n) => n.kind === "lvm_fail");
  const others = notes.filter((n) => n.kind !== "inactive_md" && n.kind !== "lvm_fail");
  if (!scanning && inactive.length) {
    app.append(h("div", { class: "card", style: "margin-bottom:32px;max-width:720px" },
      h("div", { class: "row-top" }, h("h3", {}, "시작하지 못한 디스크 묶음이 있어요"), h("span", { class: "chip chip-warn" }, "확인 필요")),
      inactive.map((n) => h("p", { class: "meta" }, n.text)),
      h("ol", { class: "meta", style: "margin:0;padding-left:20px;display:flex;flex-direction:column;gap:4px" },
        h("li", {}, "시놀로지에서 빼낸 디스크를 빠짐없이 모두 꽂았는지 확인하고 '디스크 다시 찾기'를 눌러 보세요."),
        h("li", {}, "그래도 안 되면 아래 '강제로 열기'를 쓸 수 있어요.")),
      h("div", { class: "actions" }, h("button", { class: "btn", onclick: forceDialog }, "강제로 열기 (고급)"))));
  }
  if (!scanning && lvmFail.length) {
    // 디스크는 찾았는데 그 안의 저장 공간(볼륨)을 열지 못한 경우: 디스크가 없다는 안내와 구분해서 보여 준다
    app.append(h("div", { class: "card", style: "margin-bottom:32px;max-width:720px" },
      h("div", { class: "row-top" }, h("h3", {}, "디스크는 찾았지만 저장 공간을 열지 못했어요"), h("span", { class: "chip chip-warn" }, "확인 필요")),
      lvmFail.map((n) => h("p", { class: "meta" }, n.text)),
      h("ol", { class: "meta", style: "margin:0;padding-left:20px;display:flex;flex-direction:column;gap:4px" },
        h("li", {}, "'디스크 다시 찾기'를 한 번 더 눌러 보세요."),
        h("li", {}, "SSD 캐시를 쓰던 NAS라면 캐시용 SSD도 함께 꽂아 주세요."),
        h("li", {}, "그래도 안 되면 '자세한 기록 보기'의 'LVM'과 '직접 열기' 줄을 사진으로 남겨 두세요. 원인을 찾는 데 필요해요.")),
      h("div", { class: "actions" },
        h("button", { class: "btn btn-primary", onclick: () => rescan() }, "다시 찾기"),
        S.scan.log && S.scan.log.length ? h("button", { class: "btn", onclick: showLog }, "자세한 기록 보기") : null)));
  }
  if (!scanning && others.length) {
    app.append(h("div", { class: "card", style: "margin-bottom:32px;max-width:720px" },
      h("div", { class: "row-top" }, h("h3", {}, "열 수 없는 디스크가 있어요"), h("span", { class: "chip chip-warn" }, "암호화")),
      others.map((n) => h("p", { class: "meta" }, n.text))));
  }

  if (scanning) {
    const ul = h("ul", { class: "steps" }, S.scan.steps.map((st) =>
      h("li", { class: st.state }, h("span", { class: "dot" }), h("span", {}, st.label, st.detail ? h("small", {}, " · " + st.detail) : null))));
    app.append(ul);
  }

  if (!scanning && !nas.length) {
    app.append(h("div", { class: "card", style: "margin-top:32px;max-width:640px" },
      h("h3", {}, "확인해 보세요"),
      h("ol", { class: "meta", style: "margin:0;padding-left:20px;display:flex;flex-direction:column;gap:6px" },
        h("li", {}, "꺼낼 디스크가 모두 꽂혀 있는지(SATA 케이블, 전원)"),
        h("li", {}, "USB 케이스에 넣은 디스크는 아래 '옮길 곳'에 나타나요. '꺼낼 곳으로 열기'를 눌러 주세요"),
        isWin() ? h("li", {}, "시놀로지 디스크는 윈도우에서 열 수 없어요. 부팅용 USB(ISO)를 쓰세요")
          : h("li", {}, "시놀로지 디스크는 빼낸 것을 모두 꽂아 주세요. 일부가 빠져도 대부분 열 수 있어요"),
        h("li", {}, "암호화한 디스크(비트로커, 시놀로지 암호화)는 이 버전에서 열 수 없어요")),
      h("div", { class: "actions" }, h("button", { class: "btn btn-primary", onclick: () => rescan() }, "다시 찾기"))));
  }

  if (bad.length) {
    app.append(h("div", { class: "sec" }, h("div", { class: "sec-head" }, h("h2", {}, "열지 못한 저장 공간")),
      h("div", { class: "grid" }, bad.map((s) => h("div", { class: "card" },
        h("div", { class: "row-top" }, h("h3", {}, s.device), h("span", { class: "chip chip-warn" }, "열 수 없음")),
        h("p", { class: "meta" }, `${fsName(s.fs)} · ${fmtSize(s.total)}`),
        (s.warnings || []).map((w) => h("div", { class: "warnbox" }, w)))))));
  }

  if (nas.length) {
    app.append(h("section", { class: "sec", style: "margin-top:0" },
      h("div", { class: "sec-head" }, h("h2", {}, "꺼낼 곳"), h("span", { class: "sub" }, "연결된 디스크")),
      h("div", { class: "grid" }, nas.map((s, i) => volumeCard(s, i === 0)))));
  }

  if (!scanning) { const hs = healthSection(); if (hs) app.append(hs); }

  // 옮길 곳
  if (!scanning || dest.length) {
    const devs = S.devices;
    const cards = [];
    dest.forEach((s) => cards.push(
      h("div", { class: "card" },
        h("div", { class: "row-top" }, h("h3", {}, s.name), h("span", { class: "chip chip-accent" }, "연결됨")),
        h("p", { class: "meta" }, `${fsName(s.fs)} · 남은 공간 ${fmtSize(s.free)}`),
        usageBar(s),
        h("div", { class: "actions" },
          h("button", { class: "btn", onclick: () => openDest(s) }, "내용 보기"),
          h("button", { class: "btn btn-ghost", onclick: () => ejectDest(s) }, "안전하게 제거")))));
    devs.forEach((d) => cards.push(
      h("div", { class: "card" },
        h("div", { class: "row-top" }, h("h3", {}, d.name), h("span", { class: "chip" }, fsName(d.fs))),
        h("p", { class: "meta" }, `${d.model ? d.model + " · " : ""}${fmtSize(d.size)}`),
        h("div", { class: "actions" },
          h("button", { class: "btn", onclick: (e) => connectUsb(d, e.currentTarget, false) }, "복사할 곳으로 연결"),
          h("button", { class: "btn btn-ghost", title: "이 디스크에서 자료를 꺼내려면 이쪽을 누르세요. 읽기 전용으로 열려요", onclick: (e) => connectUsb(d, e.currentTarget, true) }, "꺼낼 곳으로 열기")))));
    cards.push(h("div", { class: "card dashed" },
      h("h3", {}, "네트워크 공유 폴더"),
      h("p", { class: "meta" }, "다른 컴퓨터나 NAS의 공유 폴더로 옮겨요."),
      h("div", { class: "actions" }, h("button", { class: "btn", onclick: smbDialog }, "연결하기"))));
    app.append(h("section", { class: "sec" },
      h("div", { class: "sec-head" }, h("h2", {}, "옮길 곳"), h("span", { class: "sub" }, devs.length || dest.length ? "USB 외장 디스크를 꽂으면 여기에 나타나요" : "USB 외장 디스크를 꽂아 주세요")),
      h("div", { class: "grid" }, cards)));
  }

  if (sys.length) {
    app.append(h("details", { class: "sec" }, h("summary", { class: "muted", style: "cursor:pointer;font-weight:700" }, "시스템 영역 보기 (참고용)"),
      h("div", { class: "grid", style: "margin-top:16px" }, sys.map((s) => volumeCard(s, false, true)))));
  }

  if (!scanning) {
    app.append(h("div", { style: "margin-top:40px;display:flex;gap:16px;align-items:center;flex-wrap:wrap" },
      h("button", { class: "btn btn-link", onclick: () => rescan() }, "디스크 다시 찾기"),
      S.scan.log && S.scan.log.length ? h("button", { class: "btn btn-link", style: "color:var(--muted)", onclick: showLog }, "자세한 기록 보기") : null));
  }
}

function volumeCard(s, primary, sysArea) {
  const raidDeg = (s.raid || []).some((r) => r.degraded);
  return h("div", { class: "card" },
    h("div", { class: "row-top" }, h("h3", {}, s.name),
      h("div", { style: "display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end" },
        s.hint ? h("span", { class: "chip chip-accent" }, s.hint) : null,
        raidDeg ? h("span", { class: "chip chip-warn" }, "디스크 일부 없음") : null,
        s.encrypted && s.encrypted.length ? h("span", { class: "chip chip-warn" }, "암호화 폴더") : null)),
    h("p", { class: "meta" }, `${fsName(s.fs)}${s.model ? " · " + s.model : ""} · ${fmtSize(s.used)} 사용 / 전체 ${fmtSize(s.total)}`),
    usageBar(s),
    (s.warnings || []).map((w) => h("div", { class: "warnbox" }, w)),
    h("div", { class: "actions" },
      h("button", { class: "btn" + (primary ? " btn-primary" : ""), onclick: () => openVolume(s) }, sysArea ? "둘러보기" : "열어서 고르기")));
}

function showLog() {
  openModal((box, close) => {
    box.append(h("h2", {}, "자세한 기록"),
      h("pre", { style: "margin:0;max-height:50vh;overflow:auto;font-size:13px;white-space:pre-wrap;word-break:break-all;border:1px solid var(--line);border-radius:12px;padding:14px" }, (S.scan.log || []).join("\n") || "기록이 없어요."),
      h("div", { class: "foot" }, h("button", { class: "btn", onclick: close }, "닫기")));
  });
}

function forceDialog() {
  openModal((box, close) => {
    box.append(h("h2", {}, "디스크 묶음을 강제로 열까요?"),
      h("p", {}, "NAS가 갑자기 꺼져 디스크마다 기록이 어긋난 경우, 가장 최근 기록을 기준으로 맞춰서 열어요."),
      h("div", { class: "warnbox" }, "디스크 안의 '묶음 관리 기록'(아주 작은 영역)이 갱신될 수 있어요. 파일 내용은 바뀌지 않고, 연결은 계속 읽기 전용으로 해요."),
      h("p", { class: "muted small" }, "디스크를 더 꽂을 수 있다면 먼저 모두 꽂고 '다시 찾기'를 해 보세요."),
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "취소"),
        h("button", { class: "btn", onclick: async () => { close(); await rescan(true); } }, "강제로 열기")));
  });
}

async function rescan(force) {
  await post("/api/scan", { force: force === true });
  S.scan = { state: "running", steps: [] };
  await refreshState();
}

async function connectUsb(d, btn, readonly) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "연결하는 중…";
  try {
    const r = await post("/api/dest/mount", { dev: d.dev, readonly: !!readonly });
    toast(readonly ? "읽기 전용으로 열었어요" : "복사할 곳으로 연결했어요");
    await refreshState(); await refreshDevices();
    if (readonly) { S.cur = { src: r.id, path: "/" }; S.search = ""; S.results = null; go("browse"); loadDir(); return; }
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false; btn.textContent = old;
    return;
  }
  refreshView();
}

function refreshView() {
  if (S.view === "browse") {
    if (!srcById(S.cur.src)) {
      const d = S.sources.find((x) => x.kind === "nas" && x.role === "data");
      if (d) { S.cur = { src: d.id, path: "/" }; render(); loadDir(); } else go("home");
      return;
    }
    renderSide();
  } else render();
}

async function ejectDest(s) {
  try {
    await post("/api/dest/unmount", { id: s.id });
    toast(isWin() ? "목록에서 뺐어요. 뽑기 전에 작업 표시줄의 '하드웨어 안전하게 제거'를 눌러 주세요" : "안전하게 제거했어요. 이제 뽑아도 돼요");
    await refreshState(); await refreshDevices();
    refreshView();
  } catch (e) { toast(e.message, true); }
}

function smbDialog() {
  openModal((box, close) => {
    const host = h("input", { type: "text", placeholder: "예: 192.168.0.10", autocomplete: "off" });
    const share = h("input", { type: "text", placeholder: "예: backup", autocomplete: "off" });
    const user = h("input", { type: "text", placeholder: "비워 두면 아이디 없이 연결해요", autocomplete: "off" });
    const pw = h("input", { type: "password", autocomplete: "off" });
    const domain = h("input", { type: "text", placeholder: "보통 비워 둬요", autocomplete: "off" });
    const msg = h("p", { class: "small", style: "color:var(--danger);min-height:1.4em" });
    const ip = isWin() ? "지금 로그인한 윈도우 계정으로 연결해요. 다른 계정이 필요하면 아이디와 비밀번호를 적어 주세요."
      : S.net.length ? "이 컴퓨터의 주소: " + S.net.map((n) => n.ip).join(", ") : "네트워크(랜선)가 연결되지 않은 것 같아요.";
    const shareList = h("div", { class: "small muted" });
    const listBtn = h("button", { class: "btn btn-sm", onclick: async () => {
      msg.textContent = "";
      if (!host.value.trim()) { msg.textContent = "주소를 먼저 입력해 주세요."; return; }
      listBtn.disabled = true; listBtn.textContent = "불러오는 중…";
      try {
        const r = await post("/api/smb/shares", { host: host.value, user: user.value, password: pw.value, domain: domain.value });
        shareList.replaceChildren(r.shares.length ? h("span", {}, "눌러서 고르세요: ") : "공유 폴더를 찾지 못했어요. 이름을 직접 입력해 주세요.",
          ...r.shares.map((n) => h("button", { class: "btn btn-sm", style: "margin:4px 6px 0 0", onclick: () => { share.value = n; } }, n)));
      } catch (e) { msg.textContent = e.message; }
      listBtn.disabled = false; listBtn.textContent = "공유 폴더 목록 불러오기";
    } }, "공유 폴더 목록 불러오기");
    const go1 = h("button", { class: "btn btn-primary", onclick: async () => {
      msg.textContent = "";
      go1.disabled = true; go1.textContent = "연결하는 중…";
      try {
        await post("/api/smb/mount", { host: host.value, share: share.value, user: user.value, password: pw.value, domain: domain.value });
        close(); toast("공유 폴더에 연결했어요");
        await refreshState(); refreshView();
      } catch (e) { msg.textContent = e.message; go1.disabled = false; go1.textContent = "연결"; }
    } }, "연결");
    box.append(h("h2", {}, "네트워크 공유 폴더 연결"), h("p", { class: "muted small" }, ip),
      h("div", { class: "field" }, h("label", {}, "주소"), host, h("span", { class: "hint" }, "컴퓨터 이름이나 숫자 주소를 적어 주세요.")),
      h("div", { class: "field" }, h("label", {}, "아이디"), user),
      h("div", { class: "field" }, h("label", {}, "비밀번호"), pw),
      isWin() ? null : listBtn, shareList,
      h("div", { class: "field" }, h("label", {}, "공유 폴더 이름"), share),
      h("details", {}, h("summary", { class: "small muted", style: "cursor:pointer" }, "도메인 입력 (회사 컴퓨터 계정일 때만)"), h("div", { class: "field", style: "margin-top:10px" }, domain)),
      msg,
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "닫기"), go1));
    setTimeout(() => host.focus(), 50);
  });
}

const isWin = () => S.platform === "windows";
function applyPlatform() {
  const b = $("#btn-power");
  if (b) b.textContent = isWin() ? "끝내기" : "끄기";
  document.title = isWin() ? "디스크 꺼내기 (윈도우용)" : document.title;
}

function quitDialog() {
  openModal((box, close) => {
    box.append(h("h2", {}, "프로그램을 끝낼까요?"), h("p", { class: "muted" }, "복사가 끝났는지 확인해 주세요. USB 외장 디스크는 윈도우 작업 표시줄의 '하드웨어 안전하게 제거'로 뽑아 주세요."),
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "취소"),
        h("button", { class: "btn btn-primary", onclick: async () => {
          try { await post("/api/power", { action: "quit" }); close();
            document.body.replaceChildren(h("div", { class: "wrap" }, h("div", { class: "hero" }, h("h1", {}, "프로그램을 끝냈어요"), h("p", {}, "이 브라우저 창은 닫아도 돼요."))));
          } catch (e) { toast(e.message, true); }
        } }, "끝내기")));
  });
}

function powerDialog() {
  if (isWin()) return quitDialog();
  openModal((box, close) => {
    const act = async (a) => {
      try { await post("/api/power", { action: a }); close();
        document.body.replaceChildren(h("div", { class: "wrap" }, h("div", { class: "hero" }, h("h1", {}, a === "poweroff" ? "컴퓨터를 끄는 중이에요" : "다시 시작하는 중이에요"), h("p", {}, "화면이 꺼지면 USB를 뽑아도 돼요."))));
      } catch (e) { toast(e.message, true); }
    };
    box.append(h("h2", {}, "컴퓨터를 끌까요?"), h("p", { class: "muted" }, "연결한 디스크를 안전하게 정리한 뒤 꺼요."),
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "취소"),
        h("button", { class: "btn", onclick: () => act("reboot") }, "다시 시작"),
        h("button", { class: "btn btn-primary", onclick: () => act("poweroff") }, "끄기")));
  });
}


// ---------------------------------------------------------------- 폴더 크기 미리 보기
const skey = (src, path) => src + "\u0000" + path;
function paintSize(cell, ent) {
  if (!cell) return;
  cell.replaceChildren();
  if (!ent) {
    return;
  }
  if (ent.state === "running" || ent.state === "queued") cell.append(h("span", { class: "muted small" }, ent.state === "queued" ? "기다리는 중" : `계산 중 · ${(ent.files || 0).toLocaleString()}개`));
  else if (ent.state === "done") cell.append(h("div", { style: "font-weight:700" }, fmtSize(ent.bytes)), h("div", { class: "muted", style: "font-size:13px" }, `파일 ${ent.files.toLocaleString()}개`));
  else cell.append(h("span", { class: "muted small" }, "계산 실패"));
}
function sizeCell(key, src, path) {
  const cell = h("div", { class: "c2" });
  S.cells.set(key, cell);
  const ent = S.sizes.get(key);
  if (ent) paintSize(cell, ent);
  else cell.append(h("button", { class: "btn btn-link small", onclick: (e) => { e.stopPropagation(); queueMeasure([{ key, src, path }]); } }, "크기 보기"));
  return cell;
}
function queueMeasure(list) {
  list.forEach((x) => { if (!S.sizes.has(x.key)) { S.sizes.set(x.key, { state: "queued", files: 0, bytes: 0 }); S.mq.push(x); paintSize(S.cells.get(x.key), S.sizes.get(x.key)); } });
  pumpMeasure();
}
let _mTimer = null;
async function pumpMeasure() {
  const running = [...S.sizes.values()].filter((e) => e.state === "running").length;
  for (let i = running; i < 2 && S.mq.length; i++) {
    const x = S.mq.shift();
    try {
      const r = await post("/api/measure", { src: x.src, path: x.path });
      S.sizes.set(x.key, Object.assign(S.sizes.get(x.key), { state: "running", id: r.id }));
    } catch (e) { S.sizes.set(x.key, { state: "failed" }); }
    paintSize(S.cells.get(x.key), S.sizes.get(x.key));
  }
  if (!_mTimer) _mTimer = setInterval(async () => {
    const act = [...S.sizes.entries()].filter(([, e]) => e.state === "running");
    for (const [k, e] of act) {
      try {
        const r = await api("/api/measure/" + e.id);
        Object.assign(e, { state: r.state, bytes: r.bytes, files: r.files });
        paintSize(S.cells.get(k), e);
      } catch (err) { e.state = "failed"; paintSize(S.cells.get(k), e); }
    }
    if (S.mq.length) pumpMeasure();
    if (!act.length && !S.mq.length) { clearInterval(_mTimer); _mTimer = null; }
  }, 800);
}
function measureAllVisible() {
  const dirs = S.list.entries.filter((e) => e.type === "dir").slice(0, 60);
  const base = S.cur.path;
  queueMeasure(dirs.map((e) => { const path = joinPath(base, e.name); return { key: skey(S.cur.src, path), src: S.cur.src, path }; }));
}

// ---------------------------------------------------------------- 2. 파일 담기
function openVolume(s) {
  S.cur = { src: s.id, path: "/" };
  S.search = ""; S.results = null; S.list = { entries: [], total: 0, hidden: 0 };
  go("browse");
  loadDir();
}
const openDest = openVolume;

// 부팅하면 가장 용량이 큰 데이터 디스크를 탐색기로 바로 연다
function maybeAutoOpen() {
  if (S.autoOpened || S.view !== "home" || S.scan.state !== "done") return;
  const data = S.sources.filter((x) => x.kind === "nas" && x.role === "data");
  if (!data.length) return;
  S.autoOpened = true;
  openVolume(data.slice().sort((x, y) => y.used - x.used)[0]);
}

// ---- 왼쪽 디스크 목록
let _sideEl = null;
function sideRow(s, dest) {
  const raidDeg = (s.raid || []).some((r) => r.degraded);
  const warn = raidDeg || (s.warnings && s.warnings.length);
  const main = h("button", { class: "sitem" + (S.cur.src === s.id ? " on" : ""), onclick: () => { if (S.cur.src !== s.id || S.view !== "browse") openVolume(s); } },
    h("span", { class: "n" }, s.name, s.hint ? h("span", { class: "tag" }, s.hint) : null, warn ? h("span", { class: "dotw", title: "확인할 내용이 있어요" }) : null),
    h("span", { class: "m" }, dest ? `${fsName(s.fs)} · 남은 공간 ${fmtSize(s.free)}` : `${fsName(s.fs)} · ${fmtSize(s.used)} / ${fmtSize(s.total)}`));
  return h("div", { class: "srow" + (dest ? " dest" : "") }, main, dest ? h("button", { class: "btn btn-ghost btn-sm", title: "안전하게 제거", onclick: () => ejectDest(s) }, "제거") : null);
}
function renderSide() {
  if (!_sideEl) return;
  const data = S.sources.filter((x) => x.kind === "nas" && x.role === "data");
  const sys = S.sources.filter((x) => x.kind === "nas" && x.role === "system");
  const dest = S.sources.filter((x) => x.kind === "dest");
  const H = S.health || { disks: [] };
  const nBad = H.disks.filter((d) => d.level === "bad").length, nWarn = H.disks.filter((d) => d.level === "warn").length;
  const out = [h("h4", {}, "꺼낼 곳")];
  if (data.length) data.forEach((x) => out.push(sideRow(x))); else out.push(h("p", { class: "small muted", style: "padding:0 14px" }, "연결된 디스크가 없어요"));
  if (sys.length) out.push(h("details", { class: "sidedet" }, h("summary", {}, "시스템 영역"), sys.map((x) => sideRow(x))));
  out.push(h("h4", {}, "복사할 곳"));
  dest.forEach((x) => out.push(sideRow(x, true)));
  S.devices.forEach((d) => out.push(h("div", { class: "sdev" },
    h("div", { class: "n" }, d.name), h("div", { class: "m" }, `${fsName(d.fs)} · ${fmtSize(d.size)}`),
    h("div", { class: "sbtns" },
      h("button", { class: "btn btn-sm", onclick: (e) => connectUsb(d, e.currentTarget, false) }, "복사용으로 연결"),
      h("button", { class: "btn btn-sm btn-ghost", title: "읽기 전용으로 열어 자료를 꺼내요", onclick: (e) => connectUsb(d, e.currentTarget, true) }, "꺼낼 곳으로 열기")))));
  if (!dest.length && !S.devices.length) out.push(h("p", { class: "small muted", style: "padding:0 14px" }, "USB 외장 디스크를 꽂으면 여기에 나타나요"));
  out.push(h("button", { class: "btn btn-sm sidebtn", onclick: smbDialog }, "네트워크 공유 폴더 연결"));
  out.push(h("div", { class: "sidefoot" },
    H.disks.length ? h("button", { class: "btn btn-link small", onclick: healthDialog }, nBad ? `디스크 건강 상태 · 위험 ${nBad}개` : nWarn ? `디스크 건강 상태 · 주의 ${nWarn}개` : "디스크 건강 상태 보기") : null,
    h("button", { class: "btn btn-link small", onclick: () => go("home") }, "디스크 관리 화면"),
    h("button", { class: "btn btn-link small", onclick: () => rescan() }, "디스크 다시 찾기")));
  _sideEl.replaceChildren(...out);
}
function healthDialog() {
  openModal((box, close) => {
    const sec = healthSection();
    box.append(sec || h("p", { class: "muted" }, "건강 정보가 아직 없어요."), h("div", { class: "foot" }, h("button", { class: "btn", onclick: close }, "닫기")));
  }, true);
}

async function loadDir(append) {
  const off = append ? S.list.entries.length : 0;
  try {
    const r = await api("/api/ls?" + q({ src: S.cur.src, path: S.cur.path, sort: S.sort, order: S.order, meta: S.showMeta ? 1 : 0, offset: off, limit: 2000 }));
    S.list = { entries: append ? S.list.entries.concat(r.entries) : r.entries, total: r.total, hidden: r.hidden };
  } catch (e) {
    toast(e.message, true);
    if (S.cur.path !== "/") { S.cur.path = parentPath(S.cur.path); return loadDir(); }
    S.list = { entries: [], total: 0, hidden: 0 };
  }
  if (S.view === "browse") renderBrowseBody();
}

function navTo(path) {
  S.cur.path = path; S.search = ""; S.results = null;
  loadDir();
  renderCrumbs();
}

let _crumbsEl, _bodyEl;
function renderBrowse(host) {
  const app = h("div", { class: "main" });
  const side = h("aside", { class: "side", "aria-label": "연결된 디스크" });
  _sideEl = side;
  host.append(h("div", { class: "layout" }, side, app));
  renderSide();
  const s = srcById(S.cur.src);
  const isDest = s && s.kind === "dest";
  _crumbsEl = h("div", { class: "crumbs" });
  app.append(_crumbsEl);

  const input = h("input", { type: "search", placeholder: "이 폴더 안에서 이름으로 찾기", value: S.search, "aria-label": "파일 찾기" });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch(input.value); });
  input.addEventListener("input", () => { if (!input.value && S.results) { S.search = ""; S.results = null; renderBrowseBody(); } });
  const sortSel = h("select", { class: "sel", "aria-label": "정렬", onchange: (e) => { const [a, b] = e.target.value.split(":"); S.sort = a; S.order = b; loadDir(); } },
    [["name:asc", "이름순"], ["mtime:desc", "최근 수정순"], ["mtime:asc", "오래된 순"], ["size:desc", "큰 파일 먼저"], ["size:asc", "작은 파일 먼저"]]
      .map(([v, l]) => h("option", { value: v, selected: v === S.sort + ":" + S.order }, l)));
  const meta = h("label", { class: "toggle" }, h("input", { type: "checkbox", class: "cb", checked: S.showMeta, onchange: (e) => { S.showMeta = e.target.checked; loadDir(); } }), "숨김 폴더도 보기");
  app.append(h("div", { class: "toolbar" }, h("div", { class: "search" }, h("i", { class: "ic", "data-ic": "search" }), input), sortSel,
    h("button", { class: "btn", title: "지금 보이는 폴더들의 크기와 파일 수를 계산해요", onclick: measureAllVisible }, "폴더 크기 모두 보기"), meta));
  if (isDest) app.append(h("p", { class: "muted small", style: "margin:-4px 0 14px" }, "복사할 곳의 내용을 보고 있어요. 여기서는 파일을 담을 수 없어요."));
  _bodyEl = h("div", {});
  app.append(_bodyEl);
  renderCrumbs();
  renderBrowseBody();
}

function renderCrumbs() {
  if (!_crumbsEl) return;
  const s = srcById(S.cur.src);
  const parts = S.cur.path.split("/").filter(Boolean);
  const els = [h("button", { class: "crumb" + (parts.length ? "" : " last"), onclick: () => parts.length && navTo("/") }, s ? s.name : "")];
  let acc = "";
  parts.forEach((p, i) => {
    acc += "/" + p;
    const path = acc;
    els.push(h("span", { class: "sep" }, "›"));
    els.push(h("button", { class: "crumb" + (i === parts.length - 1 ? " last" : ""), onclick: () => i < parts.length - 1 && navTo(path) }, p));
  });
  _crumbsEl.replaceChildren(...els);
}

function extOf(n) { const m = /\.([A-Za-z0-9]{1,5})$/.exec(n); return m ? m[1].toUpperCase() : ""; }

function renderBrowseBody() {
  if (!_bodyEl) return;
  const s = srcById(S.cur.src);
  const canPick = s && s.kind === "nas";
  const rows = S.results ? S.results.results : S.list.entries;
  const mk = (e) => {
    const path = S.results ? e.path : joinPath(S.cur.path, e.name);
    const it = { src: S.cur.src, path, name: e.name, type: e.type, size: e.size };
    const k = bkey(it);
    const on = S.basket.has(k);
    const openable = e.type === "dir" || e.type === "file";
    const cb = canPick && openable ? h("input", { type: "checkbox", class: "cb", checked: on, "aria-label": e.name + " 담기", onchange: (ev) => { toggleBasket(it, ev.target.checked); ev.target.closest(".lrow").classList.toggle("sel", ev.target.checked); } }) : null;
    const icon = e.type === "dir" ? h("span", { class: "fi dir" })
      : e.type === "file" ? h("span", { class: "fi file" }, extOf(e.name) || "파일")
      : h("span", { class: "fi " + e.type }, e.type === "link" ? "링크" : "기타");
    const label = e.recycle ? e.name + "  (휴지통)" : e.name;
    const nameBtn = h("button", { class: "name", onclick: () => {
      if (e.type === "dir") navTo(path);
      else if (e.type === "file") previewFile(it);
    }, disabled: !openable }, icon, h("span", { class: "t" }, label, S.results ? h("span", { class: "path" }, parentPath(path)) : null));
    return h("div", { class: "lrow" + (on ? " sel" : "") + (e.meta ? " meta-row" : "") },
      h("div", { class: "c0" }, cb), nameBtn,
      e.type === "dir" ? sizeCell(skey(S.cur.src, path), S.cur.src, path) : h("div", { class: "c2" }, e.type === "file" ? fmtSize(e.size) : ""),
      h("div", { class: "c3" }, fmtDate(e.mtime)));
  };
  const head = h("div", { class: "lrow head" },
    h("div", { class: "c0" }, canPick && rows.length ? h("input", { type: "checkbox", class: "cb", "aria-label": "전체 담기", onchange: (ev) => {
      rows.filter((e) => e.type === "dir" || e.type === "file").forEach((e) => {
        const path = S.results ? e.path : joinPath(S.cur.path, e.name);
        toggleBasket({ src: S.cur.src, path, name: e.name, type: e.type, size: e.size }, ev.target.checked, true);
      });
      renderBrowseBody(); renderTray();
    } }) : null),
    h("div", {}, S.results ? `찾은 결과 ${rows.length}개${S.results.truncated ? " (일부만 보여요)" : ""}` : `${S.list.total}개`
      + (S.list.hidden ? ` · 숨김 ${S.list.hidden}개` : "")),
    h("div", { class: "c2" }, "크기"), h("div", { class: "c3" }, "수정한 날짜"));
  S.cells = new Map();
  const box = h("div", { class: "list" }, head);
  if (!rows.length) box.append(h("div", { class: "empty" }, S.results ? "찾는 이름의 파일이 없어요." : "비어 있는 폴더예요."));
  rows.forEach((e) => box.append(mk(e)));
  if (!S.results && S.list.entries.length < S.list.total) {
    box.append(h("div", { class: "more" }, h("button", { class: "btn", onclick: () => loadDir(true) }, `더 보기 (${S.list.total - S.list.entries.length}개 남음)`)));
  }
  _bodyEl.replaceChildren(box);
}

async function doSearch(text) {
  text = text.trim();
  if (!text) { S.search = ""; S.results = null; return renderBrowseBody(); }
  S.search = text;
  _bodyEl.replaceChildren(h("div", { class: "empty" }, "찾는 중이에요…"));
  try {
    S.results = await api("/api/search?" + q({ src: S.cur.src, path: S.cur.path, q: text }));
  } catch (e) { toast(e.message, true); S.results = null; }
  renderBrowseBody();
}

function toggleBasket(it, on, silent) {
  const k = bkey(it);
  if (on) {
    // 이미 담은 폴더 안의 항목은 따로 담지 않는다
    for (const x of S.basket.values()) {
      if (x.src === it.src && x.type === "dir" && (it.path === x.path || it.path.startsWith(x.path.replace(/\/$/, "") + "/"))) return;
    }
    // 새로 담은 폴더 안에 있던 항목은 정리
    if (it.type === "dir") {
      for (const [kk, x] of [...S.basket]) {
        if (x.src === it.src && x.path.startsWith(it.path.replace(/\/$/, "") + "/")) S.basket.delete(kk);
      }
    }
    S.basket.set(k, it);
  } else S.basket.delete(k);
  if (!silent) renderTray();
}

function renderTray() {
  const root = $("#tray-root");
  root.replaceChildren();
  if (S.view !== "browse" || !S.basket.size) return;
  const items = [...S.basket.values()];
  const names = items.slice(0, 3).map((i) => i.name).join(", ") + (items.length > 3 ? ` 외 ${items.length - 3}개` : "");
  root.append(h("div", { class: "tray side-aware" }, h("div", { class: "tray-in" },
    h("div", { class: "info" }, h("div", { class: "big" }, `바구니에 ${items.length}개 담았어요`), h("div", { class: "sub" }, names)),
    h("button", { class: "btn btn-ghost", onclick: basketDialog }, "목록 보기"),
    h("button", { class: "btn btn-primary", onclick: () => { S.copy.step = 1; S.copy.job = null; go("copy"); } }, "옮길 곳 고르기"))));
}

function basketDialog() {
  openModal((box, close) => {
    const list = h("div", { class: "list" });
    const draw = () => {
      list.replaceChildren(...[...S.basket.values()].map((it) =>
        h("div", { class: "lrow", style: "grid-template-columns:minmax(0,1fr) 90px" },
          h("div", { class: "name", style: "padding:10px 12px;cursor:default" }, h("span", { class: "fi " + (it.type === "dir" ? "dir" : "file") }, it.type === "dir" ? "" : (extOf(it.name) || "파일")),
            h("span", { class: "t" }, it.name, h("span", { class: "path" }, (srcById(it.src) || {}).name + " · " + parentPath(it.path)))),
          h("div", { class: "c2", style: "padding-right:8px" }, h("button", { class: "btn btn-sm btn-ghost", onclick: () => { S.basket.delete(bkey(it)); draw(); renderTray(); if (!S.basket.size) close(); if (S.view === "browse") renderBrowseBody(); } }, "빼기")))));
    };
    draw();
    box.append(h("h2", {}, "바구니에 담은 목록"), list,
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost btn-danger-text", onclick: () => { S.basket.clear(); close(); renderTray(); renderBrowseBody(); } }, "모두 비우기"), h("button", { class: "btn", onclick: close }, "닫기")));
  }, true);
}

const IMG = ["JPG", "JPEG", "PNG", "GIF", "WEBP", "BMP", "SVG"];
const VID = ["MP4", "WEBM", "MOV", "M4V", "OGV"];
const AUD = ["MP3", "WAV", "OGG", "M4A", "AAC"];
const TXT = ["TXT", "LOG", "CSV", "JSON", "XML", "MD", "INI", "CONF", "HTML", "HTM", "CSS", "JS", "PY", "SH", "SQL", "YAML", "YML"];

function previewFile(it) {
  const ext = extOf(it.name);
  const url = "/api/raw?" + q({ src: it.src, path: it.path });
  const s = srcById(it.src);
  openModal((box, close) => {
    const body = h("div", { class: "preview-box" });
    if (IMG.includes(ext)) body.append(h("img", { src: url, alt: it.name }));
    else if (VID.includes(ext)) body.append(h("video", { src: url, controls: true }));
    else if (AUD.includes(ext)) body.append(h("audio", { src: url, controls: true, style: "margin:40px" }));
    else if (TXT.includes(ext)) {
      body.append(h("pre", {}, "불러오는 중…"));
      api("/api/text?" + q({ src: it.src, path: it.path })).then((r) => { body.firstChild.textContent = r.text + (r.truncated ? "\n\n… (앞부분만 보여 드려요)" : ""); })
        .catch((e) => { body.firstChild.textContent = e.message; });
    } else body.append(h("p", { class: "muted", style: "padding:40px" }, "이 형식은 여기서 미리 볼 수 없어요. 옮긴 뒤 원래 프로그램으로 열어 보세요."));
    const inBasket = S.basket.has(bkey(it));
    box.append(h("h2", { style: "word-break:break-all" }, it.name),
      h("p", { class: "muted small" }, `${fmtSize(it.size)} · ${it.path}`), body,
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "닫기"),
        s && s.kind === "nas" ? h("button", { class: "btn", onclick: () => { toggleBasket(it, !inBasket); close(); renderBrowseBody(); } }, inBasket ? "바구니에서 빼기" : "바구니에 담기") : null));
  }, true);
}

// ---------------------------------------------------------------- 3. 옮길 곳 고르기 / 확인
let _destList;
function renderCopy(app) {
  const items = [...S.basket.values()];
  const dests = S.sources.filter((s) => s.kind === "dest");
  const C = S.copy;
  app.append(h("div", { style: "margin-bottom:12px" }, h("button", { class: "btn btn-link", onclick: () => { if (C.step === 2) { C.step = 1; render(); } else go("browse"); } }, "← 이전")));

  if (C.step === 1) {
    app.append(h("section", { class: "hero" }, h("h1", {}, "어디로\n옮길까요?"), h("p", {}, `바구니에 담은 ${items.length}개를 복사해요. 원본은 그대로 남아요.`)));
    if (!dests.length) {
      app.append(h("div", { class: "panel", style: "max-width:640px" }, h("h3", {}, "옮길 곳이 아직 없어요"),
        h("p", { class: "muted" }, "USB 외장 디스크를 꽂거나 네트워크 공유 폴더를 연결해 주세요."),
        connectorsBlock()));
      return;
    }
    if (!C.dest || !dests.find((d) => d.id === C.dest)) { C.dest = dests[0].id; C.destPath = "/"; }
    const choices = h("div", { style: "display:flex;flex-direction:column;gap:10px" }, dests.map((d) =>
      h("button", { class: "choice" + (d.id === C.dest ? " on" : ""), onclick: () => { C.dest = d.id; C.destPath = "/"; render(); } },
        h("span", { class: "radio" }), h("span", {}, h("div", { class: "t" }, d.name), h("div", { class: "s" }, `${fsName(d.fs)} · 남은 공간 ${fmtSize(d.free)}`)))));
    _destList = h("div", {});
    const crumbs = h("div", { class: "crumbs", id: "dcrumbs" });
    const next = h("button", { class: "btn btn-primary", id: "btn-next", onclick: startPlan }, "다음");
    app.append(h("div", { class: "panel" },
      h("h3", {}, "1. 옮길 디스크"), choices, S.devices.length ? connectorsBlock() : null,
      h("h3", { style: "margin-top:12px" }, "2. 저장할 폴더"), h("p", { class: "muted small", style: "margin-top:-8px" }, "지금 보이는 폴더 안에 저장돼요. 원하는 폴더를 열어 주세요."),
      crumbs, _destList,
      h("div", { class: "end", style: "justify-content:space-between" },
        h("button", { class: "btn", onclick: newFolderDialog }, h("i", { class: "ic", "data-ic": "plus" }), "새 폴더 만들기"), next)));
    loadDestDir();
  }
}

function connectorsBlock() {
  const rows = S.devices.map((d) => h("div", { class: "choice", style: "cursor:default" },
    h("span", {}, h("div", { class: "t" }, d.name), h("div", { class: "s" }, `${fsName(d.fs)} · ${fmtSize(d.size)}`)),
    h("button", { class: "btn btn-sm", style: "margin-left:auto", onclick: (e) => connectUsb(d, e.currentTarget, false) }, "복사할 곳으로 연결")));
  return h("div", { class: "opt-group" }, h("h3", {}, "연결할 수 있는 곳"), rows,
    h("div", {}, h("button", { class: "btn btn-sm", onclick: smbDialog }, "네트워크 공유 폴더 연결")));
}

async function loadDestDir() {
  const C = S.copy;
  const d = srcById(C.dest);
  const parts = C.destPath.split("/").filter(Boolean);
  const cr = $("#dcrumbs");
  if (cr) {
    const els = [h("button", { class: "crumb" + (parts.length ? "" : " last"), onclick: () => { C.destPath = "/"; loadDestDir(); } }, d ? d.name : "")];
    let acc = "";
    parts.forEach((p, i) => { acc += "/" + p; const path = acc; els.push(h("span", { class: "sep" }, "›"), h("button", { class: "crumb" + (i === parts.length - 1 ? " last" : ""), onclick: () => { C.destPath = path; loadDestDir(); } }, p)); });
    cr.replaceChildren(...els);
  }
  try {
    const r = await api("/api/ls?" + q({ src: C.dest, path: C.destPath, limit: 1000 }));
    const dirs = r.entries.filter((e) => e.type === "dir");
    if (!_destList) return;
    _destList.replaceChildren(h("div", { class: "list" }, dirs.length ? dirs.map((e) =>
      h("div", { class: "lrow", style: "grid-template-columns:minmax(0,1fr)" }, h("button", { class: "name", style: "padding:10px 16px", onclick: () => { C.destPath = joinPath(C.destPath, e.name); loadDestDir(); } }, h("span", { class: "fi dir" }), h("span", { class: "t" }, e.name))))
      : h("div", { class: "empty", style: "padding:28px 20px" }, "하위 폴더가 없어요. 이 위치에 그대로 저장하거나 새 폴더를 만들어 주세요.")));
  } catch (e) { toast(e.message, true); }
}

function newFolderDialog() {
  openModal((box, close) => {
    const inp = h("input", { type: "text", placeholder: "예: 시놀로지 백업 2026-12" });
    const msg = h("p", { class: "small", style: "color:var(--danger);min-height:1.4em" });
    const ok = h("button", { class: "btn btn-primary", onclick: async () => {
      try { await post("/api/mkdir", { src: S.copy.dest, path: S.copy.destPath, name: inp.value }); close();
        S.copy.destPath = joinPath(S.copy.destPath, inp.value.trim()); loadDestDir(); }
      catch (e) { msg.textContent = e.message; }
    } }, "만들기");
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") ok.click(); });
    box.append(h("h2", {}, "새 폴더 만들기"), h("p", { class: "muted small" }, "지금 보이는 폴더 안에 만들어요."), h("div", { class: "field" }, inp), msg,
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "취소"), ok));
    setTimeout(() => inp.focus(), 50);
  });
}

async function startPlan() {
  const C = S.copy;
  const btn = $("#btn-next");
  if (btn) { btn.disabled = true; btn.textContent = "크기를 계산하는 중…"; }
  try {
    const items = [...S.basket.values()].map((i) => ({ src: i.src, path: i.path }));
    let job = await post("/api/copy/plan", { items, dest: C.dest, dest_path: C.destPath });
    while (job.state === "planning") {
      await new Promise((r) => setTimeout(r, 400));
      job = await api("/api/jobs/" + job.id);
      if (btn) btn.textContent = "크기를 계산하는 중…";
    }
    if (job.state !== "ready") throw new Error(job.message || "준비하지 못했어요.");
    C.job = job; C.step = 2;
    go("progress");   // 확인 화면은 진행 화면에서 이어서 보여 줌
  } catch (e) {
    toast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = "다음"; }
  }
}

// ---------------------------------------------------------------- 4. 확인 → 진행 → 결과
function renderProgress(app) {
  const C = S.copy;
  const job = C.job;
  if (!job) return go("home");
  if (job.state === "ready") return renderConfirm(app);
  return renderRunning(app);
}

function radioGroup(name, val, opts, onSel) {
  return h("div", { class: "opt-group" }, opts.map(([v, t, s]) =>
    h("button", { class: "choice" + (v === val ? " on" : ""), onclick: () => onSel(v) }, h("span", { class: "radio" }), h("span", {}, h("div", { class: "t" }, t), s ? h("div", { class: "s" }, s) : null))));
}

function renderConfirm(app) {
  const C = S.copy, job = C.job;
  const d = srcById(C.dest);
  const short = job.total_bytes > job.dest_free;
  const hasBig = (job.warnings || []).length;
  app.append(h("div", { style: "margin-bottom:12px" }, h("button", { class: "btn btn-link", onclick: () => { C.step = 1; go("copy"); } }, "← 이전")));
  app.append(h("section", { class: "hero" }, h("h1", {}, "이대로\n옮길까요?"), h("p", {}, "복사가 시작되면 원본은 그대로 남고, 복사본만 새로 만들어져요.")));
  app.append(h("div", { class: "panel" },
    h("div", { class: "stats" },
      h("div", { class: "stat" }, h("div", { class: "k" }, "옮길 파일"), h("div", { class: "v" }, job.total_files.toLocaleString() + "개")),
      h("div", { class: "stat" }, h("div", { class: "k" }, "전체 크기"), h("div", { class: "v" }, fmtSize(job.total_bytes))),
      h("div", { class: "stat" }, h("div", { class: "k" }, "남는 공간"), h("div", { class: "v", style: short ? "color:var(--danger)" : "" }, fmtSize(job.dest_free)))),
    h("p", { class: "muted" }, `저장할 곳: ${d ? d.name : ""} › ${C.destPath === "/" ? "맨 위 폴더" : C.destPath.slice(1).replace(/\//g, " › ")}`),
    (job.warnings || []).map((w) => h("div", { class: "warnbox" }, w)),
    job.error_count ? h("div", { class: "warnbox" }, `읽지 못한 항목이 ${job.error_count}개 있어요. 나머지만 복사돼요.`) : null,
    h("div", { class: "opt-group" }, h("h3", {}, "같은 이름의 파일이 이미 있으면"),
      radioGroup("conflict", C.conflict, [["rename", "새 이름으로 같이 저장", "내용이 같은 파일은 건너뛰고, 다르면 '이름 (2)'로 저장해요. 가장 안전해요."], ["skip", "건너뛰기", "이미 있는 파일은 손대지 않아요."], ["overwrite", "덮어쓰기", "복사할 곳의 파일을 바꿔요."]], (v) => { C.conflict = v; render(); })),
    h("div", { class: "opt-group" }, h("h3", {}, "복사 확인 방법"),
      radioGroup("verify", C.verify, [["size", "빠르게", "파일 크기가 맞는지 확인해요."], ["hash", "꼼꼼하게 (더 오래 걸려요)", "복사한 내용을 다시 읽어 원본과 비교해요. 중요한 자료에 알맞아요."]], (v) => { C.verify = v; render(); })),
    h("div", { class: "end" },
      h("button", { class: "btn btn-primary", disabled: short || job.total_files === 0, onclick: startCopy }, "복사 시작"),
      h("button", { class: "btn btn-ghost", onclick: () => { C.step = 1; go("copy"); } }, "다시 고르기")),
    job.total_files === 0 ? h("p", { class: "muted small" }, "복사할 파일이 없어요.") : null));
}

async function startCopy() {
  const C = S.copy;
  try {
    C.job = await post(`/api/jobs/${C.job.id}/start`, { conflict: C.conflict, verify: C.verify });
    render(); pollJob();
  } catch (e) { toast(e.message, true); }
}

function pollJob() {
  clearInterval(S.jobTimer);
  S.jobTimer = setInterval(async () => {
    try {
      S.copy.job = await api("/api/jobs/" + S.copy.job.id);
      if (S.view === "progress") updateRunning();
      if (!["running", "planning"].includes(S.copy.job.state)) { clearInterval(S.jobTimer); render(); }
    } catch (e) { /* 일시적인 끊김은 무시 */ }
  }, 700);
}

let R = {};
function renderRunning(app) {
  const job = S.copy.job;
  const running = job.state === "running";
  if (running) {
    R = { pct: h("div", { class: "pct" }), bar: h("i"), line: h("p", { class: "muted" }), cur: h("div", { class: "cur" }), speed: h("div", { class: "v" }), eta: h("div", { class: "v" }), err: h("div", { class: "v" }) };
    app.append(h("section", { class: "hero" }, h("h1", {}, "옮기는 중이에요"), h("p", {}, "이 화면을 닫지 말고 기다려 주세요. 도중에 USB를 뽑으면 안 돼요.")));
    app.append(h("div", { class: "panel" }, R.pct, h("div", { class: "bigbar" }, R.bar), R.line, R.cur,
      h("div", { class: "stats" }, h("div", { class: "stat" }, h("div", { class: "k" }, "속도"), R.speed), h("div", { class: "stat" }, h("div", { class: "k" }, "남은 시간"), R.eta), h("div", { class: "stat" }, h("div", { class: "k" }, "건너뛴/오류"), R.err)),
      h("div", { class: "end" }, h("button", { class: "btn", onclick: async () => { await post(`/api/jobs/${job.id}/cancel`); toast("멈추는 중이에요…"); } }, "멈추기"))));
    updateRunning();
    if (!S.jobTimer) pollJob();
    return;
  }
  // 끝난 뒤
  const ok = job.state === "done" && !job.error_count && !job.damaged_count;
  const dest = srcById(job.dest_id);
  const title = job.state === "done" ? (job.error_count ? "옮겼지만 확인할 것이 있어요" : job.damaged_count ? "일부만 읽어서 옮겼어요" : "모두 옮겼어요") : job.state === "cancelled" ? "복사를 멈췄어요" : "복사가 멈췄어요";
  app.append(h("section", { class: "hero" }, h("div", { class: "okmark" + (ok ? "" : " warnmark"), style: "margin-bottom:20px" }), h("h1", {}, title),
    h("p", {}, job.message || (ok ? "복사본을 확인한 뒤 디스크를 안전하게 제거해 주세요." : "아래 내용을 확인해 주세요."))));
  const errs = (job.errors || []).concat((job.scan_errors || []).map((e) => e));
  app.append(h("div", { class: "panel" },
    h("div", { class: "stats" },
      h("div", { class: "stat" }, h("div", { class: "k" }, "처리한 파일"), h("div", { class: "v" }, `${job.done_files.toLocaleString()} / ${job.total_files.toLocaleString()}`)),
      h("div", { class: "stat" }, h("div", { class: "k" }, "복사한 용량"), h("div", { class: "v" }, fmtSize(job.done_bytes))),
      h("div", { class: "stat" }, h("div", { class: "k" }, "걸린 시간"), h("div", { class: "v" }, fmtDur(job.elapsed))),
      h("div", { class: "stat" }, h("div", { class: "k" }, "이미 있어 건너뜀"), h("div", { class: "v" }, job.skipped_files + "개")),
      h("div", { class: "stat" }, h("div", { class: "k" }, "오류"), h("div", { class: "v", style: job.error_count ? "color:var(--danger)" : "" }, job.error_count + "건"))),
    job.renamed_count ? h("div", { class: "warnbox" }, `복사할 디스크에서 쓸 수 없는 글자가 들어 있는 ${job.renamed_count}개는 이름을 조금 바꿔 저장했어요. 결과 보고서에 적혀 있어요.`) : null,
    job.damaged_count ? h("div", {}, h("h3", { style: "margin-bottom:6px" }, `일부만 읽어서 저장한 파일 ${job.damaged_count}개`),
      h("p", { class: "muted small", style: "margin-bottom:10px" }, "읽지 못한 부분은 빈 값으로 채웠어요. 이름 뒤에 '(일부 손상)'을 붙였고, 열리지 않거나 일부가 깨져 보일 수 있어요."),
      h("div", { class: "errlist" }, job.damaged.map((d) => h("div", {}, h("b", { style: "color:var(--warn)" }, `읽지 못한 부분 ${fmtSize(d.bytes)}`), d.saved_as)))) : null,
    errs.length ? h("div", {}, h("h3", { style: "margin-bottom:10px" }, "복사하지 못한 파일"), h("div", { class: "errlist" }, errs.map((e) => h("div", {}, h("b", {}, e.message), e.path)))) : null,
    h("div", { class: "end" },
      dest && dest.kind === "dest" && dest.role === "usb" ? h("button", { class: "btn btn-primary", onclick: async () => { await ejectDest(dest); go("home"); } }, "안전하게 제거") : h("button", { class: "btn btn-primary", onclick: () => { S.basket.clear(); go("home"); } }, "처음으로"),
      job.retryable ? h("button", { class: "btn", onclick: retryDialog }, `실패한 ${job.retryable}개 다시 시도`) : null,
      h("button", { class: "btn", id: "btn-rep", onclick: saveReport }, job.report_path ? "보고서 저장됨: " + job.report_path : "결과 보고서 저장"),
      h("button", { class: "btn btn-ghost", onclick: () => { S.basket.clear(); S.copy.job = null; S.copy.step = 1; go("browse"); loadDir(); } }, "더 옮기기"))));
}

function updateRunning() {
  const j = S.copy.job;
  if (!R.pct || j.state !== "running") return;
  const pct = j.total_bytes ? Math.min(100, (j.done_bytes / j.total_bytes) * 100) : 0;
  R.pct.textContent = pct.toFixed(pct >= 100 ? 0 : 1) + "%";
  R.bar.style.width = pct + "%";
  R.line.textContent = `${fmtSize(j.done_bytes)} / ${fmtSize(j.total_bytes)} · 파일 ${j.done_files.toLocaleString()} / ${j.total_files.toLocaleString()}개`;
  R.cur.textContent = j.current ? "‎" + j.current : "";
  R.speed.textContent = j.speed ? fmtSize(j.speed) + "/초" : "계산 중";
  R.eta.textContent = j.eta ? fmtDur(j.eta) : (j.speed ? "거의 다 됐어요" : "계산 중");
  R.err.textContent = `${j.skipped_files}개 / ${j.error_count}건`;
}


function retryDialog() {
  const job = S.copy.job;
  let mode = "plain";
  openModal((box, close) => {
    const wrap = h("div", { class: "opt-group" });
    const draw = () => wrap.replaceChildren(...[
      ["plain", "그대로 다시 시도", "잠시 쉬었다가 디스크가 다시 읽히는 경우가 있어요. 온전한 파일만 저장돼요."],
      ["salvage", "읽을 수 있는 부분까지 복사", "읽지 못하는 부분은 빈 값으로 채우고, 이름 뒤에 '(일부 손상)'을 붙여 따로 저장해요. 사진·영상의 일부라도 건지고 싶을 때 알맞아요."],
    ].map(([v, t, s]) => h("button", { class: "choice" + (v === mode ? " on" : ""), onclick: () => { mode = v; draw(); } },
      h("span", { class: "radio" }), h("span", {}, h("div", { class: "t" }, t), h("div", { class: "s" }, s)))));
    draw();
    box.append(h("h2", {}, `실패한 ${job.retryable}개를 다시 시도할까요?`),
      h("p", { class: "muted" }, "불량이 있는 디스크를 계속 읽으면 상태가 더 나빠질 수 있어요. 꼭 필요한 파일부터 시도해 주세요."), wrap,
      h("div", { class: "foot" }, h("button", { class: "btn btn-ghost", onclick: close }, "취소"),
        h("button", { class: "btn btn-primary", onclick: async () => {
          try {
            S.copy.job = await post(`/api/jobs/${job.id}/retry`, { salvage: mode === "salvage" });
            close(); render(); pollJob();
          } catch (e) { toast(e.message, true); }
        } }, "시작")));
  });
}

async function saveReport() {
  const btn = $("#btn-rep");
  try {
    const r = await post(`/api/jobs/${S.copy.job.id}/report`);
    S.copy.job.report_path = r.name;
    if (btn) btn.textContent = "보고서 저장됨: " + r.name;
    toast("복사한 곳에 결과 보고서를 저장했어요");
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- 동기화
async function refreshState() {
  try {
    const st = await api("/api/state");
    S.sources = st.sources; S.scan = st.scan; S.busy = st.busy;
    if (st.platform !== S.platform) { S.platform = st.platform; applyPlatform(); }
  } catch (e) { /* 다음에 다시 */ }
}
async function refreshHealth() {
  try { S.health = await api("/api/health"); } catch (e) { /* 무시 */ }
}
async function refreshDevices() {
  try {
    const d = await api("/api/devices");
    S.devices = d.devices; S.net = d.net;
  } catch (e) { /* 무시 */ }
}

let _sig = "", _tickN = 0;
async function tick() {
  await refreshState();
  _tickN++;
  const watch = ["home", "browse", "copy"].includes(S.view);
  if (watch && (S.view === "home" || _tickN % 2 === 0)) await refreshDevices();
  if (S.scan.state === "done" && (S.view === "home" || S.view === "browse")) await refreshHealth();
  maybeAutoOpen();
  if (S.view === "progress" || S.view === "browse" && S.copy.job && S.copy.job.state === "running") return;
  const sig = JSON.stringify([S.view, S.sources.map((x) => [x.id, S.view === "home" ? x.free : 0]), S.scan.state, S.view === "home" ? S.scan.steps : 0,
    S.devices.map((d) => d.dev), S.health.state, S.health.updated, (S.scan.notes || []).length]);
  if (sig !== _sig) {
    _sig = sig;
    if (document.querySelector(".modal-bg")) return;
    if (S.view === "home") render();
    else if (S.view === "browse") refreshView();
    else if (S.view === "copy" && S.copy.step === 1) render();
  }
}

$("#brand").addEventListener("click", () => { if (S.view !== "progress" || !(S.copy.job && S.copy.job.state === "running")) go("home"); });
$("#btn-power").addEventListener("click", powerDialog);

(async function init() {
  await refreshState();
  await refreshDevices();
  render();
  maybeAutoOpen();
  setInterval(tick, 1500);
})();
