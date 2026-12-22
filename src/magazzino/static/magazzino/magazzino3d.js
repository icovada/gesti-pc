// Vista 3D di un locale del magazzino: mobili divisi in vani, contenuto,
// ricerca, pannello con le pagine dei vani e, per chi può, editor del layout.
//
// Coordinate: il server usa metri con l'origine in un angolo del pavimento
// (x lungo la larghezza, y lungo la profondità). In scena il locale è centrato
// nell'origine, Y è l'alto e la y del server diventa Z.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "three/addons/renderers/CSS2DRenderer.js";

const root = document.getElementById("m3d");
const $ = (sel) => root.querySelector(sel);
const scenaEl = $("[data-scena]");
const pannello = $("[data-pannello]");
const corpo = $("[data-corpo]");
const inputCerca = $("[data-cerca]");
const boxRisultati = $("[data-risultati]");
const avvisoEl = $("[data-avviso]");
const btnModifica = $("[data-modifica]");
const editBarra = $("[data-edit-barra]");
const bannerScegli = $("[data-banner-scegli]");
const csrf = root.dataset.csrf;

const SNAP = 0.1; // metri
const DEFAULT_MOBILE = {
  nome: "", tipo: "scaffale", rotazione: 0,
  larghezza: 1.0, profondita: 0.5, altezza: 2.0, righe: 4, colonne: 2,
};
const TIPI = [
  ["scaffale", "Scaffale"], ["armadio", "Armadio"],
  ["cassettiera", "Cassettiera"], ["area", "Area a terra / bancale"],
];

// --- Stato -------------------------------------------------------------------
let dati = null;            // risposta di dati.json
let modifica = false;       // editor del layout attivo
let selVano = null;         // token del vano selezionato
let selMobile = null;       // id del mobile selezionato (editor)
let scegliVano = null;      // callback quando si sceglie un vano col tocco
let evidenziati = new Set(); // token dei vani trovati dalla ricerca
const vani = new Map();      // token -> { mesh, vano, mobile, gruppo }
const mobili = new Map();    // id -> { gruppo, mobile, label, materiali }

// --- WebGL? ---------------------------------------------------------------------
function webglDisponibile() {
  try {
    const c = document.createElement("canvas");
    return !!(window.WebGLRenderingContext && (c.getContext("webgl2") || c.getContext("webgl")));
  } catch (e) {
    return false;
  }
}
if (!webglDisponibile()) {
  $("[data-caricamento]").textContent =
    "Il 3D non è disponibile su questo dispositivo: usa l'elenco dei vani qui sotto.";
  document.querySelector(".m3d-elenco").open = true;
  throw new Error("WebGL non disponibile");
}

// Altezza della barra in alto, per occupare il resto dello schermo.
const topbar = document.querySelector(".topbar");
const aggiornaAltezza = () =>
  root.style.setProperty("height", `calc(100dvh - ${topbar ? topbar.offsetHeight : 0}px)`);
aggiornaAltezza();

// --- Colori dal tema -----------------------------------------------------------
let colori = {};
function leggiColori() {
  const s = getComputedStyle(document.documentElement);
  const c = (nome, riserva) => new THREE.Color((s.getPropertyValue(nome) || riserva).trim() || riserva);
  colori = {
    sfondo: c("--bg", "#f4f4f2"),
    pavimento: c("--surface-2", "#efeeea"),
    griglia: c("--border", "#e0dfda"),
    muro: c("--text-3", "#7a7974"),
    mobile: c("--text-2", "#52514e"),
    pannello: c("--surface", "#fcfcfb"),
    accento: c("--accent", "#2a78d6"),
    pieno: new THREE.Color("#b98a5a"),
    scadenza: c("--series-2", "#eb6834"),
    scaduto: c("--danger", "#c62f2f"),
    scorta: c("--series-4", "#8a5cd0"),
    manutenzione: new THREE.Color("#d9a400"),
    errore: c("--danger", "#c62f2f"),
  };
  const scuro = colori.sfondo.getHSL({}).l < 0.4;
  colori.scuro = scuro;
}
leggiColori();

// --- Renderer, scena, camera -------------------------------------------------------
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
// Telefoni economici: niente risoluzione piena oltre 2×.
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, navigator.hardwareConcurrency <= 4 ? 1.5 : 2));
scenaEl.prepend(renderer.domElement);
renderer.domElement.setAttribute("aria-label", "Vista 3D del locale");
renderer.domElement.tabIndex = 0;

const labelRenderer = new CSS2DRenderer();
labelRenderer.domElement.className = "m3d-etichette";
scenaEl.prepend(labelRenderer.domElement);
renderer.domElement.after(labelRenderer.domElement);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(50, 1, 0.05, 200);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.12;
controls.maxPolarAngle = Math.PI / 2 - 0.04;
controls.minDistance = 0.6;
controls.screenSpacePanning = false;

scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8a80, 1.6));
const sole = new THREE.DirectionalLight(0xffffff, 1.4);
sole.position.set(4, 10, 6);
scene.add(sole);

const ambiente = new THREE.Group(); // pavimento e muri
const arredo = new THREE.Group();   // mobili
scene.add(ambiente, arredo);
const muri = []; // { mesh, normale, centro }

function ridimensiona() {
  const w = scenaEl.clientWidth;
  const h = scenaEl.clientHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  labelRenderer.setSize(w, h);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  richiediRender();
}
new ResizeObserver(ridimensiona).observe(scenaEl);
window.addEventListener("resize", aggiornaAltezza);

// --- Rendering su richiesta -----------------------------------------------------
let renderRichiesto = false;
let animazioni = []; // funzioni (t) -> true finché attive
function richiediRender() {
  if (renderRichiesto) return;
  renderRichiesto = true;
  requestAnimationFrame(frame);
}
function frame(t) {
  renderRichiesto = false;
  const mosso = controls.update();
  animazioni = animazioni.filter((a) => a(t));
  aggiornaMuri();
  aggiornaPulsazione(t);
  renderer.render(scene, camera);
  labelRenderer.render(scene, camera);
  if (mosso || animazioni.length || evidenziati.size) richiediRender();
}
controls.addEventListener("change", richiediRender);

// --- Conversioni di coordinate ---------------------------------------------------
const L = () => dati.locale.larghezza;
const P = () => dati.locale.profondita;
const aScena = (x, y) => new THREE.Vector3(x - L() / 2, 0, y - P() / 2);
const daScena = (v) => ({ x: v.x + L() / 2, y: v.z + P() / 2 });
const arrotonda = (v) => Math.round(v / SNAP) * SNAP;

function ingombro(m, x = m.x, y = m.y, rot = m.rotazione) {
  const ruotato = rot === 90 || rot === 270;
  const dx = (ruotato ? m.profondita : m.larghezza) / 2;
  const dy = (ruotato ? m.larghezza : m.profondita) / 2;
  return [x - dx, y - dy, x + dx, y + dy];
}
function posizioneValida(m, x, y, rot = m.rotazione) {
  const [x0, y0, x1, y1] = ingombro(m, x, y, rot);
  const eps = 1e-6;
  if (x0 < -eps || y0 < -eps || x1 > L() + eps || y1 > P() + eps) return false;
  return dati.mobili.every((a) => {
    if (a.id === m.id) return true;
    const [a0, b0, a1, b1] = ingombro(a);
    return !(x0 < a1 - eps && a0 < x1 - eps && y0 < b1 - eps && b0 < y1 - eps);
  });
}

// --- Costruzione della scena ---------------------------------------------------------
function svuota(gruppo) {
  gruppo.traverse((o) => {
    if (o.geometry) o.geometry.dispose();
    if (o.material) [].concat(o.material).forEach((m) => m.dispose());
    if (o.isCSS2DObject) o.element.remove();
  });
  gruppo.clear();
}

function costruisciAmbiente() {
  svuota(ambiente);
  muri.length = 0;
  scene.background = colori.sfondo;
  const { larghezza: l, profondita: p, altezza: h } = dati.locale;

  const pav = new THREE.Mesh(
    new THREE.PlaneGeometry(l, p),
    new THREE.MeshStandardMaterial({ color: colori.pavimento, roughness: 0.95 }),
  );
  pav.rotation.x = -Math.PI / 2;
  pav.name = "pavimento";
  ambiente.add(pav);

  // Griglia da 50 cm, solo dentro il locale.
  const punti = [];
  for (let x = 0.5; x < l; x += 0.5) punti.push(x - l / 2, 0.002, -p / 2, x - l / 2, 0.002, p / 2);
  for (let z = 0.5; z < p; z += 0.5) punti.push(-l / 2, 0.002, z - p / 2, l / 2, 0.002, z - p / 2);
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(punti, 3));
  ambiente.add(new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: colori.griglia })));

  // Muri: semitrasparenti; quelli tra la camera e il centro si nascondono.
  const spessore = 0.08;
  const defs = [
    [l + spessore * 2, h, spessore, 0, -p / 2 - spessore / 2, new THREE.Vector3(0, 0, -1)],
    [l + spessore * 2, h, spessore, 0, p / 2 + spessore / 2, new THREE.Vector3(0, 0, 1)],
    [spessore, h, p, -l / 2 - spessore / 2, 0, new THREE.Vector3(-1, 0, 0)],
    [spessore, h, p, l / 2 + spessore / 2, 0, new THREE.Vector3(1, 0, 0)],
  ];
  for (const [w, hh, d, x, z, normale] of defs) {
    const mat = new THREE.MeshStandardMaterial({
      color: colori.muro, transparent: true, opacity: 0.12, depthWrite: false,
    });
    const muro = new THREE.Mesh(new THREE.BoxGeometry(w, hh, d), mat);
    muro.position.set(x, hh / 2, z);
    const bordo = new THREE.LineSegments(
      new THREE.EdgesGeometry(muro.geometry),
      new THREE.LineBasicMaterial({ color: colori.muro, transparent: true, opacity: 0.5 }),
    );
    muro.add(bordo);
    ambiente.add(muro);
    muri.push({ mesh: muro, normale, centro: muro.position.clone() });
  }
}

function aggiornaMuri() {
  for (const m of muri) {
    const verso = camera.position.clone().sub(m.centro).dot(m.normale);
    m.mesh.visible = verso < 0;
  }
}

// Numero pseudo-casuale stabile da un testo (le casse in un vano non ballano).
function hash(s) {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return () => ((h = Math.imul(h ^ (h >>> 15), 2246822507) >>> 0) % 1000) / 1000;
}

function coloreStato(stato) {
  return {
    pieno: colori.pieno, scadenza: colori.scadenza, scaduto: colori.scaduto,
    scorta: colori.scorta, manutenzione: colori.manutenzione,
  }[stato]
    || colori.pieno;
}

function costruisciMobile(m) {
  const gruppo = new THREE.Group();
  gruppo.position.copy(aScena(m.x, m.y));
  // Rotazione 90: il fronte (asse +Z locale) guarda verso x crescente.
  gruppo.rotation.y = THREE.MathUtils.degToRad(m.rotazione);
  gruppo.userData = { tipo: "mobile", id: m.id };

  const w = m.larghezza, d = m.profondita, h = m.altezza;
  const matStruttura = new THREE.MeshStandardMaterial({ color: colori.mobile, roughness: 0.6, metalness: 0.3 });
  const matPannello = new THREE.MeshStandardMaterial({ color: colori.pannello, roughness: 0.8 });
  const materiali = [matStruttura, matPannello];
  const box = (bw, bh, bd, x, y, z, mat) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(bw, bh, bd), mat);
    mesh.position.set(x, y, z);
    mesh.userData = { tipo: "mobile", id: m.id };
    gruppo.add(mesh);
    return mesh;
  };

  const t = 0.03; // spessore di montanti e ripiani
  const base = m.tipo === "area" ? 0.14 : m.tipo === "scaffale" ? 0.06 : t;
  const altezzaUtile = h - base - (m.tipo === "area" ? 0 : t);
  const ch = altezzaUtile / m.righe;
  const cw = (w - (m.tipo === "area" ? 0 : 2 * t)) / m.colonne;

  if (m.tipo === "scaffale") {
    for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
      box(t, h, t, sx * (w / 2 - t / 2), h / 2, sz * (d / 2 - t / 2), matStruttura);
    }
    for (let r = 0; r <= m.righe; r++) {
      box(w, 0.018, d, 0, base + r * ch - (r === 0 ? 0.009 : 0), 0, matPannello);
    }
  } else if (m.tipo === "armadio" || m.tipo === "cassettiera") {
    box(t, h, d, -w / 2 + t / 2, h / 2, 0, matPannello);
    box(t, h, d, w / 2 - t / 2, h / 2, 0, matPannello);
    box(w, h, t, 0, h / 2, -d / 2 + t / 2, matPannello);
    box(w, t, d, 0, h - t / 2, 0, matPannello);
    box(w, t, d, 0, t / 2, 0, matPannello);
    for (let r = 1; r < m.righe; r++) box(w - 2 * t, 0.015, d - t, 0, base + r * ch, t / 2, matPannello);
    for (let c = 1; c < m.colonne; c++) box(0.015, altezzaUtile, d - t, -w / 2 + t + c * cw, base + altezzaUtile / 2, t / 2, matPannello);
  } else {
    // Area a terra: un bancale con le assi.
    const assi = Math.max(3, Math.round(w / 0.25));
    for (let i = 0; i < assi; i++) {
      box(w / assi - 0.02, 0.025, d, -w / 2 + (i + 0.5) * (w / assi), base - 0.0125, 0, matPannello);
    }
    for (const sz of [-1, 0, 1]) box(w, base - 0.025, 0.1, 0, (base - 0.025) / 2, sz * (d / 2 - 0.05), matStruttura);
  }

  // Vani: un volume invisibile (per il tocco) con dentro il contenuto.
  const offsetX = m.tipo === "area" ? -w / 2 : -w / 2 + t;
  for (const v of m.vani) {
    const cx = offsetX + (v.colonna - 0.5) * cw;
    const cy = base + (v.riga - 0.5) * ch;
    const hit = new THREE.Mesh(
      new THREE.BoxGeometry(cw * 0.96, ch * 0.94, d * 0.96),
      new THREE.MeshBasicMaterial({ color: colori.accento, transparent: true, opacity: 0, depthWrite: false }),
    );
    hit.position.set(cx, cy, 0);
    hit.userData = { tipo: "vano", token: v.token };
    gruppo.add(hit);

    const contenuto = new THREE.Group();
    hit.add(contenuto);
    const colore = coloreStato(v.stato);
    if (v.stato !== "vuoto") {
      if (m.tipo === "cassettiera") {
        // Il cassetto pieno ha il frontale colorato.
        const fronte = new THREE.Mesh(
          new THREE.BoxGeometry(cw * 0.94, ch * 0.88, 0.02),
          new THREE.MeshStandardMaterial({ color: colore, roughness: 0.7 }),
        );
        fronte.position.set(0, 0, d / 2 - 0.01);
        fronte.userData = hit.userData;
        contenuto.add(fronte);
      } else {
        // Qualche cassa, di misura stabile per vano.
        const rnd = hash(v.token);
        const n = Math.min(v.contenuto.length, 3);
        let x = -cw * 0.44;
        for (let i = 0; i < n; i++) {
          const bw = Math.min(cw * (0.22 + rnd() * 0.18), cw * 0.44 - x);
          if (bw < 0.05) break;
          const bh = ch * (0.45 + rnd() * 0.35);
          const bd = d * (0.6 + rnd() * 0.3);
          const cassa = new THREE.Mesh(
            new THREE.BoxGeometry(bw, bh, bd),
            new THREE.MeshStandardMaterial({ color: colore.clone().offsetHSL(0, 0, (rnd() - 0.5) * 0.12), roughness: 0.85 }),
          );
          cassa.position.set(x + bw / 2, -ch * 0.47 + bh / 2, (rnd() - 0.5) * (d - bd) * 0.5);
          cassa.userData = hit.userData;
          contenuto.add(cassa);
          x += bw + 0.015;
        }
      }
    } else if (m.tipo === "cassettiera") {
      const fronte = new THREE.Mesh(
        new THREE.BoxGeometry(cw * 0.94, ch * 0.88, 0.02),
        new THREE.MeshStandardMaterial({ color: colori.pannello, roughness: 0.7 }),
      );
      fronte.position.set(0, 0, d / 2 - 0.01);
      fronte.userData = hit.userData;
      contenuto.add(fronte);
    }
    if (m.tipo === "cassettiera") {
      const maniglia = new THREE.Mesh(new THREE.BoxGeometry(cw * 0.3, 0.015, 0.02), matStruttura);
      maniglia.position.set(0, ch * 0.25, d / 2 + 0.01);
      maniglia.userData = hit.userData;
      contenuto.add(maniglia);
    }
    vani.set(v.token, { mesh: hit, vano: v, mobile: m, gruppo });
  }

  // Etichetta col nome, sopra il mobile.
  const el = document.createElement("div");
  el.className = "m3d-label";
  el.textContent = m.nome;
  const label = new CSS2DObject(el);
  label.position.set(0, h + 0.15, 0);
  gruppo.add(label);

  arredo.add(gruppo);
  mobili.set(m.id, { gruppo, mobile: m, label, materiali });
}

function costruisci() {
  svuota(arredo);
  vani.clear();
  mobili.clear();
  costruisciAmbiente();
  dati.mobili.forEach(costruisciMobile);
  aggiornaSelezione();
  applicaRicerca();
  richiediRender();
}

// --- Camera ------------------------------------------------------------------
function vistaInsieme(animata = true) {
  const { larghezza: l, profondita: p, altezza: h } = dati.locale;
  // Sul telefono in verticale serve più distanza per vedere tutto il locale.
  const dist = (Math.max(l, p) * 1.05 + 2) * Math.max(1, 1.1 / camera.aspect);
  const destinazione = new THREE.Vector3(l * 0.35, Math.max(h * 1.6, dist * 0.75), p / 2 + dist * 0.6);
  vola(destinazione, new THREE.Vector3(0, 0, 0), animata);
  controls.maxDistance = dist * 3;
}

function vola(posizione, target, animata = true) {
  if (!animata) {
    camera.position.copy(posizione);
    controls.target.copy(target);
    richiediRender();
    return;
  }
  const p0 = camera.position.clone();
  const t0 = controls.target.clone();
  let inizio = null;
  const durata = 650;
  animazioni.push((t) => {
    if (inizio === null) inizio = t;
    const k = Math.min(1, (t - inizio) / durata);
    const e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
    camera.position.lerpVectors(p0, posizione, e);
    controls.target.lerpVectors(t0, target, e);
    return k < 1;
  });
  richiediRender();
}

function volaAlVano(token) {
  const info = vani.get(token);
  if (!info) return;
  const centro = new THREE.Vector3();
  info.mesh.getWorldPosition(centro);
  // Davanti al fronte del mobile (asse +Z locale), un po' dall'alto.
  const fronte = new THREE.Vector3(0, 0, 1).applyQuaternion(info.gruppo.quaternion);
  const dist = Math.max(1.6, info.mobile.larghezza * 1.1);
  const pos = centro.clone().add(fronte.multiplyScalar(dist)).add(new THREE.Vector3(0, 0.6, 0));
  // Sul telefono il pannello copre la parte bassa: puntiamo un po' più in basso.
  const target = centro.clone();
  if (window.innerWidth <= 760 && !pannello.hidden) target.y -= 0.35;
  vola(pos, target);
}

// --- Selezione, evidenziazione, ricerca ---------------------------------------------
const contorno = new THREE.LineSegments(
  new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)),
  new THREE.LineBasicMaterial({ color: 0xffffff, depthTest: false, transparent: true }),
);
contorno.renderOrder = 10;
contorno.visible = false;
scene.add(contorno);

function aggiornaSelezione() {
  contorno.material.color.copy(colori.accento);
  contorno.visible = false;
  const evidenziaLabel = new Set();
  if (!modifica && selVano && vani.has(selVano)) {
    const { mesh, gruppo } = vani.get(selVano);
    mesh.geometry.computeBoundingBox();
    const size = mesh.geometry.boundingBox.getSize(new THREE.Vector3());
    gruppo.updateMatrixWorld();
    contorno.position.copy(mesh.getWorldPosition(new THREE.Vector3()));
    contorno.quaternion.copy(gruppo.quaternion);
    contorno.scale.copy(size);
    contorno.visible = true;
    evidenziaLabel.add(vani.get(selVano).mobile.id);
  }
  if (modifica && selMobile && mobili.has(selMobile)) {
    const { mobile, gruppo } = mobili.get(selMobile);
    contorno.position.copy(gruppo.position).add(new THREE.Vector3(0, mobile.altezza / 2, 0));
    contorno.quaternion.copy(gruppo.quaternion);
    contorno.scale.set(mobile.larghezza + 0.04, mobile.altezza + 0.04, mobile.profondita + 0.04);
    contorno.visible = true;
    evidenziaLabel.add(selMobile);
  }
  for (const [id, { label }] of mobili) label.element.classList.toggle("sel", evidenziaLabel.has(id));
  richiediRender();
}

function aggiornaPulsazione(t) {
  const k = evidenziati.size ? 0.35 + 0.25 * Math.sin(t / 220) : 0;
  for (const [token, { mesh }] of vani) {
    const on = evidenziati.has(token);
    mesh.material.opacity = on ? k : hoverToken === token && !modifica ? 0.15 : 0;
  }
}

function terminiRicerca() {
  return inputCerca.value.toLowerCase().split(/\s+/).filter(Boolean);
}

function applicaRicerca() {
  const termini = terminiRicerca();
  evidenziati = new Set();
  const trovati = [];
  if (termini.length) {
    for (const [token, { vano }] of vani) {
      const righe = vano.contenuto.filter((c) => termini.every((t) => c.cerca.includes(t)));
      if (righe.length) {
        evidenziati.add(token);
        trovati.push({ token, vano, righe });
      }
    }
  }
  // Attenua i mobili senza risultati.
  for (const [, { gruppo, mobile }] of mobili) {
    const conRisultati = !termini.length || mobile.vani.some((v) => evidenziati.has(v.token));
    gruppo.traverse((o) => {
      if (!o.material || o.isCSS2DObject || (o.userData.tipo === "vano" && o.material.isMeshBasicMaterial)) return;
      if (o.material.transparent === conRisultati) {
        o.material.transparent = !conRisultati;
        o.material.needsUpdate = true;
      }
      o.material.opacity = conRisultati ? 1 : 0.25;
    });
  }
  mostraRisultati(termini, trovati);
  richiediRender();
  return trovati;
}

function mostraRisultati(termini, trovati) {
  if (!termini.length || document.activeElement !== inputCerca) {
    boxRisultati.hidden = true;
    return;
  }
  boxRisultati.replaceChildren();
  if (!trovati.length) {
    const p = document.createElement("p");
    p.textContent = "Nessun vano contiene questo, in questo locale.";
    boxRisultati.append(p);
  }
  for (const { token, vano, righe } of trovati.slice(0, 20)) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = righe.map((r) => r.testo).join(", ");
    const s = document.createElement("span");
    s.className = "muted";
    s.textContent = vano.etichetta;
    b.append(s);
    b.addEventListener("mousedown", (e) => e.preventDefault()); // non perdere il focus prima del click
    b.addEventListener("click", () => {
      boxRisultati.hidden = true;
      inputCerca.blur();
      apriVano(token);
    });
    boxRisultati.append(b);
  }
  boxRisultati.hidden = false;
}

let timerCerca = null;
inputCerca.addEventListener("input", () => {
  clearTimeout(timerCerca);
  timerCerca = setTimeout(applicaRicerca, 120);
});
inputCerca.addEventListener("focus", applicaRicerca);
inputCerca.addEventListener("blur", () => setTimeout(() => (boxRisultati.hidden = true), 150));
inputCerca.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    const trovati = applicaRicerca();
    if (trovati.length) {
      boxRisultati.hidden = true;
      inputCerca.blur();
      apriVano(trovati[0].token);
    }
  } else if (e.key === "Escape") {
    inputCerca.value = "";
    applicaRicerca();
    inputCerca.blur();
  }
});

// --- Pannello: pagine del server caricate come frammenti -----------------------------
function mostraPannello() {
  pannello.hidden = false;
  ridimensiona();
}
function chiudiPannello() {
  pannello.hidden = true;
  selVano = null;
  selMobile = null;
  if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  aggiornaSelezione();
  ridimensiona();
}
$("[data-chiudi]").addEventListener("click", chiudiPannello);

// L'URL dell'ultima pagina caricata nel pannello: i form senza action ci tornano.
let urlFrammento = null;

async function caricaFrammento(url, opzioni = {}) {
  corpo.classList.add("caricamento");
  try {
    const risposta = await fetch(url, {
      credentials: "same-origin",
      ...opzioni,
      headers: { "X-Frammento": "1", ...(opzioni.headers || {}) },
    });
    const html = await risposta.text();
    if (risposta.status === 401) {
      window.location.reload(); // sessione scaduta: la pagina rifà il login
      return;
    }
    urlFrammento = risposta.url;
    corpo.innerHTML = html;
    corpo.scrollTop = 0;
    preparaFrammento();
    const vanoEl = corpo.querySelector("[data-vano]");
    if (opzioni.method === "POST") {
      // Dopo un'operazione il contenuto è cambiato: ridisegna il 3D.
      await ricarica();
    }
    if (vanoEl) {
      selVano = vanoEl.dataset.vano;
      aggiornaSelezione();
      history.replaceState(null, "", `#vano=${selVano}`);
    }
  } catch (e) {
    corpo.innerHTML = '<p class="error-text">Connessione non riuscita. Riprova.</p>';
  } finally {
    corpo.classList.remove("caricamento");
  }
}

function urlInterno(href) {
  try {
    const u = new URL(href, location.href);
    return u.origin === location.origin && u.pathname.startsWith("/app/magazzino/")
      && !u.pathname.endsWith("/etichette/") && u.pathname !== location.pathname ? u : null;
  } catch (e) {
    return null;
  }
}

corpo.addEventListener("click", (e) => {
  const a = e.target.closest("a[href]");
  if (!a || a.target || e.ctrlKey || e.metaKey) return;
  const u = urlInterno(a.getAttribute("href"));
  if (!u) return;
  e.preventDefault();
  // Un link a un vano di questo locale: anche la camera ci va.
  const m = u.pathname.match(/\/vano\/([^/]+)\/$/);
  if (m && vani.has(m[1].toUpperCase())) {
    apriVano(m[1].toUpperCase());
  } else {
    caricaFrammento(u.href);
  }
});

corpo.addEventListener("submit", (e) => {
  const form = e.target;
  if ((form.method || "get").toLowerCase() !== "post") return;
  const destinazione = form.getAttribute("action") || urlFrammento;
  if (!destinazione || !urlInterno(destinazione)) return;
  e.preventDefault();
  caricaFrammento(new URL(destinazione, location.href).href, { method: "POST", body: new FormData(form) });
});


function preparaFrammento() {
  // Scanner di Telegram per le pagine nel pannello (metti qui, scegli vano).
  if (window.MagazzinoScanner) window.MagazzinoScanner.prepara(corpo);
  // Accanto a ogni scelta di un vano: "Scegli nel 3D".
  corpo.querySelectorAll("select[data-scegli-vano]").forEach((select) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn secondary scegli-3d";
    b.textContent = "Scegli nel 3D";
    b.addEventListener("click", () => {
      iniziaScelta((token) => {
        select.value = token;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
    select.after(b);
  });
}

function iniziaScelta(callback) {
  scegliVano = callback;
  pannello.classList.add("in-attesa");
  bannerScegli.hidden = false;
  if (window.innerWidth <= 760) pannello.hidden = true;
}
function fineScelta() {
  scegliVano = null;
  pannello.classList.remove("in-attesa");
  bannerScegli.hidden = true;
  pannello.hidden = false;
  ridimensiona();
}
$("[data-annulla-scegli]").addEventListener("click", fineScelta);

function apriVano(token) {
  if (!vani.has(token)) return;
  selVano = token;
  selMobile = null;
  aggiornaSelezione();
  mostraPannello();
  apriPagina(vani.get(token).vano.url);
  volaAlVano(token);
}

function apriPagina(url) {
  return caricaFrammento(url);
}

// --- Avvisi -----------------------------------------------------------------
let timerAvviso = null;
function avviso(testo) {
  avvisoEl.textContent = testo;
  avvisoEl.hidden = false;
  clearTimeout(timerAvviso);
  timerAvviso = setTimeout(() => (avvisoEl.hidden = true), 4000);
}

// --- Puntatore: tocco, hover, trascinamento ----------------------------------------
const raycaster = new THREE.Raycaster();
const puntatore = new THREE.Vector2();
const pianoPavimento = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
let hoverToken = null;
let pressione = null; // { x, y, t, mobileId, offset }
let trascinamento = null; // { id, x, y, valida }

function aggiornaPuntatore(e) {
  const r = renderer.domElement.getBoundingClientRect();
  puntatore.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  raycaster.setFromCamera(puntatore, camera);
}

function colpito() {
  const hits = raycaster.intersectObjects(arredo.children, true);
  for (const h of hits) {
    const o = h.object;
    if (o.userData.tipo === "vano" && !modifica) return { tipo: "vano", token: o.userData.token };
    if (o.userData.tipo === "vano" && modifica) {
      // In modifica un vano vale come il suo mobile.
      const info = vani.get(o.userData.token);
      if (info) return { tipo: "mobile", id: info.mobile.id };
    }
    if (o.userData.tipo === "mobile") {
      if (!modifica) continue; // senza editor si guardano solo i vani
      return { tipo: "mobile", id: o.userData.id };
    }
  }
  return null;
}

function puntoPavimento() {
  const p = new THREE.Vector3();
  return raycaster.ray.intersectPlane(pianoPavimento, p) ? p : null;
}

renderer.domElement.addEventListener("pointerdown", (e) => {
  if (!dati) return;
  aggiornaPuntatore(e);
  pressione = { x: e.clientX, y: e.clientY, t: performance.now() };
  if (modifica) {
    const h = colpito();
    if (h && h.tipo === "mobile") {
      const m = mobili.get(h.id).mobile;
      const p = puntoPavimento();
      if (p) {
        const q = daScena(p);
        pressione.mobileId = h.id;
        pressione.offset = { x: m.x - q.x, y: m.y - q.y };
        controls.enabled = false;
        renderer.domElement.setPointerCapture(e.pointerId);
      }
    }
  }
});

renderer.domElement.addEventListener("pointermove", (e) => {
  if (!dati) return;
  aggiornaPuntatore(e);
  if (pressione && pressione.mobileId) {
    const spostato = Math.hypot(e.clientX - pressione.x, e.clientY - pressione.y) > 6;
    if (!spostato && !trascinamento) return;
    const p = puntoPavimento();
    if (!p) return;
    const m = mobili.get(pressione.mobileId).mobile;
    const q = daScena(p);
    const x = arrotonda(q.x + pressione.offset.x);
    const y = arrotonda(q.y + pressione.offset.y);
    const valida = posizioneValida(m, x, y);
    trascinamento = { id: m.id, x, y, valida };
    const { gruppo } = mobili.get(m.id);
    gruppo.position.copy(aScena(x, y));
    tingiMobile(m.id, valida ? null : colori.errore);
    selMobile = m.id;
    aggiornaSelezione();
    return;
  }
  if (e.pointerType === "mouse" && !pressione) {
    const h = colpito();
    const token = h && h.tipo === "vano" ? h.token : null;
    const cursore = h ? "pointer" : "";
    renderer.domElement.style.cursor = cursore;
    if (token !== hoverToken) {
      hoverToken = token;
      richiediRender();
    }
  }
});

function tingiMobile(id, colore) {
  const { gruppo } = mobili.get(id);
  gruppo.traverse((o) => {
    if (!o.material || !o.material.emissive) return;
    o.material.emissive.copy(colore || new THREE.Color(0x000000));
    o.material.emissiveIntensity = colore ? 0.6 : 0;
  });
  richiediRender();
}

renderer.domElement.addEventListener("pointerup", async (e) => {
  if (!dati || !pressione) return;
  const tocco = Math.hypot(e.clientX - pressione.x, e.clientY - pressione.y) < 6
    && performance.now() - pressione.t < 500;
  const premuto = pressione;
  pressione = null;
  controls.enabled = true;

  if (trascinamento) {
    const { id, x, y, valida } = trascinamento;
    trascinamento = null;
    tingiMobile(id, null);
    const m = mobili.get(id).mobile;
    if (!valida) {
      avviso("Lì non ci sta: esce dai muri o tocca un altro mobile.");
      mobili.get(id).gruppo.position.copy(aScena(m.x, m.y));
      aggiornaSelezione();
      return;
    }
    if (x !== m.x || y !== m.y) await salvaMobile({ ...m, x, y });
    return;
  }
  if (!tocco) return;

  aggiornaPuntatore(e);
  const h = colpito();
  if (scegliVano) {
    if (h && h.tipo === "vano") {
      const cb = scegliVano;
      fineScelta();
      cb(h.token);
      selVano = h.token;
      aggiornaSelezione();
    }
    return;
  }
  if (modifica) {
    if (h && h.tipo === "mobile") apriEditorMobile(h.id);
    else if (premuto.mobileId === undefined) {
      selMobile = null;
      aggiornaSelezione();
    }
    return;
  }
  if (h && h.tipo === "vano") apriVano(h.token);
});

renderer.domElement.addEventListener("pointerleave", () => {
  if (hoverToken) {
    hoverToken = null;
    richiediRender();
  }
});

// --- Editor del layout ---------------------------------------------------------
function urlMobile(id) {
  return id ? `${root.dataset.nuovoMobile}${id}/` : root.dataset.nuovoMobile;
}

async function chiamaJson(url, corpoJson) {
  const risposta = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
    body: corpoJson === undefined ? "{}" : JSON.stringify(corpoJson),
  });
  let json = null;
  try {
    json = await risposta.json();
  } catch (e) {
    json = { ok: false, errori: [`Errore del server (${risposta.status}).`] };
  }
  return json;
}

const CAMPI_MOBILE = ["nome", "tipo", "x", "y", "rotazione", "larghezza", "profondita", "altezza", "righe", "colonne"];

async function salvaMobile(m) {
  const corpoJson = Object.fromEntries(CAMPI_MOBILE.map((k) => [k, m[k]]));
  for (const k of ["x", "y", "larghezza", "profondita", "altezza"]) corpoJson[k] = Number(corpoJson[k]).toFixed(2);
  const prima = new Set(dati.mobili.map((x) => x.id));
  const json = await chiamaJson(urlMobile(m.id), corpoJson);
  if (!json.ok) {
    avviso(json.errori.join(" "));
    costruisci(); // rimette tutto com'era
    return { ok: false, errori: json.errori };
  }
  dati = json.dati;
  const nuovo = dati.mobili.find((x) => !prima.has(x.id));
  selMobile = m.id || (nuovo && nuovo.id) || selMobile;
  costruisci();
  return { ok: true };
}

function postoLibero(m) {
  for (let y = m.profondita / 2 + 0.1; y <= P() - m.profondita / 2; y += 0.1) {
    for (let x = m.larghezza / 2 + 0.1; x <= L() - m.larghezza / 2; x += 0.1) {
      if (posizioneValida({ ...m, id: null }, arrotonda(x), arrotonda(y))) return [arrotonda(x), arrotonda(y)];
    }
  }
  return null;
}

$("[data-aggiungi]") && $("[data-aggiungi]").addEventListener("click", async () => {
  const nuovo = { ...DEFAULT_MOBILE, nome: `Scaffale ${String.fromCharCode(65 + dati.mobili.length % 26)}` };
  const posto = postoLibero(nuovo);
  if (!posto) {
    avviso("Non c'è spazio libero per un nuovo scaffale da 1 × 0,5 m.");
    return;
  }
  [nuovo.x, nuovo.y] = posto;
  const esito = await salvaMobile(nuovo);
  if (esito.ok) apriEditorMobile(selMobile);
});

function impostaModifica(attiva) {
  modifica = attiva;
  btnModifica.setAttribute("aria-pressed", String(attiva));
  btnModifica.textContent = attiva ? "Fine modifiche" : "Modifica layout";
  editBarra.hidden = !attiva;
  selVano = null;
  selMobile = null;
  pannello.hidden = true;
  hoverToken = null;
  aggiornaSelezione();
  ridimensiona();
  if (attiva) {
    inputCerca.value = "";
    applicaRicerca();
    // Dall'alto si sposta meglio.
    const { larghezza: l, profondita: p } = dati.locale;
    vola(new THREE.Vector3(0, Math.max(l, p) * 1.25 + 1, p * 0.35), new THREE.Vector3(0, 0, 0));
  }
}
btnModifica && btnModifica.addEventListener("click", () => impostaModifica(!modifica));

function campo(label, nome, valore, attributi = "") {
  return `<div class="field"><label for="ed-${nome}">${label}</label>
    <input id="ed-${nome}" name="${nome}" value="${valore}" ${attributi}></div>`;
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function apriEditorMobile(id) {
  const info = mobili.get(id);
  if (!info) return;
  const m = info.mobile;
  selMobile = id;
  aggiornaSelezione();
  urlFrammento = null;
  corpo.innerHTML = `
    <form class="form m3d-form-mobile" novalidate>
      <h1>${esc(m.nome)}</h1>
      ${campo("Nome", "nome", esc(m.nome), 'maxlength="50" required')}
      <div class="field"><label for="ed-tipo">Tipo</label><select id="ed-tipo" name="tipo">
        ${TIPI.map(([v, n]) => `<option value="${v}"${v === m.tipo ? " selected" : ""}>${n}</option>`).join("")}
      </select></div>
      <div class="field-trio">
        ${campo("Largh. (m)", "larghezza", m.larghezza, 'type="number" step="0.05" min="0.1" inputmode="decimal"')}
        ${campo("Prof. (m)", "profondita", m.profondita, 'type="number" step="0.05" min="0.1" inputmode="decimal"')}
        ${campo("Alt. (m)", "altezza", m.altezza, 'type="number" step="0.05" min="0.1" inputmode="decimal"')}
      </div>
      <div class="field-pair">
        ${campo("Righe", "righe", m.righe, 'type="number" min="1" max="20" inputmode="numeric"')}
        ${campo("Colonne", "colonne", m.colonne, 'type="number" min="1" max="20" inputmode="numeric"')}
      </div>
      <div class="field"><label>Rotazione</label><div class="rotazioni">
        ${[0, 90, 180, 270].map((r) => `<button type="button" class="btn secondary" data-rot="${r}" aria-pressed="${r === m.rotazione}">${r}°</button>`).join("")}
      </div></div>
      <p class="error-text" data-errori hidden></p>
      <div class="row">
        <button class="btn" type="submit">Salva</button>
        <a class="btn secondary" href="${root.dataset.etichette}?mobili=${m.id}" target="_blank" rel="noopener">Etichette QR</a>
        <button class="btn link" type="button" data-elimina>Elimina</button>
      </div>
      <p class="muted">${m.righe * m.colonne} vani. Per spostarlo, trascinalo nella scena.</p>
    </form>`;
  mostraPannello();
  const form = corpo.querySelector("form");
  let rotazione = m.rotazione;
  form.querySelectorAll("[data-rot]").forEach((b) => b.addEventListener("click", () => {
    rotazione = Number(b.dataset.rot);
    form.querySelectorAll("[data-rot]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  }));
  const errori = form.querySelector("[data-errori]");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const f = new FormData(form);
    const nuovo = { ...m, rotazione };
    for (const k of ["nome", "tipo"]) nuovo[k] = f.get(k);
    for (const k of ["larghezza", "profondita", "altezza"]) nuovo[k] = Number(f.get(k));
    for (const k of ["righe", "colonne"]) nuovo[k] = parseInt(f.get(k), 10);
    if (!posizioneValida(nuovo, nuovo.x, nuovo.y, rotazione)) {
      errori.textContent = "Con queste misure o questa rotazione esce dai muri o tocca un altro mobile.";
      errori.hidden = false;
      return;
    }
    const esito = await salvaMobile(nuovo);
    if (esito.ok) apriEditorMobile(m.id);
    else {
      errori.textContent = esito.errori.join(" ");
      errori.hidden = false;
    }
  }, true);
  form.querySelector("[data-elimina]").addEventListener("click", async () => {
    if (!confirm(`Eliminare «${m.nome}»? Si può solo se è vuoto.`)) return;
    const json = await chiamaJson(`${urlMobile(m.id)}elimina/`);
    if (!json.ok) {
      errori.textContent = json.errori.join(" ");
      errori.hidden = false;
      return;
    }
    dati = json.dati;
    selMobile = null;
    pannello.hidden = true;
    costruisci();
    ridimensiona();
  });
}

// --- Dati e avvio ---------------------------------------------------------------
async function ricarica() {
  const risposta = await fetch(root.dataset.dati, { credentials: "same-origin" });
  if (!risposta.ok) throw new Error(`dati.json: ${risposta.status}`);
  dati = await risposta.json();
  costruisci();
}

function vanoDalHash() {
  const m = location.hash.match(/vano=([0-9A-Za-z]+)/);
  return m ? m[1].toUpperCase() : null;
}

$("[data-vista]").addEventListener("click", () => vistaInsieme());
window.addEventListener("hashchange", () => {
  const token = vanoDalHash();
  if (!token || token === selVano) return;
  if (vani.has(token)) apriVano(token);
  else window.location.href = `/m/${token}`; // vano di un altro locale
});
document.addEventListener("gestipc:themechange", () => {
  leggiColori();
  costruisci();
});
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  leggiColori();
  costruisci();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !pannello.hidden && document.activeElement === document.body) {
    if (scegliVano) fineScelta();
    else chiudiPannello();
  }
});

(async () => {
  try {
    await ricarica();
  } catch (e) {
    $("[data-caricamento]").textContent = "Impossibile caricare il magazzino. Ricarica la pagina.";
    return;
  }
  $("[data-caricamento]").remove();
  ridimensiona();
  vistaInsieme(false);
  if (btnModifica && !dati.mobili.length) impostaModifica(true);
  const token = vanoDalHash();
  if (token && vani.has(token)) apriVano(token);
  const cerca = new URLSearchParams(location.search).get("cerca");
  if (cerca) {
    inputCerca.value = cerca;
    const trovati = applicaRicerca();
    if (!token && trovati.length) apriVano(trovati[0].token);
  }
})();
