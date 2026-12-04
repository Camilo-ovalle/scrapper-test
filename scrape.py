#!/usr/bin/env python3
"""
Extrae TODO el texto de una página (incluso con sesión iniciada) y lo guarda en .txt.
Antes de extraer, abre colapsables, acordeones, <details>, pestañas, botones
"ver más / leer más / cargar más", y hace scroll para cargar contenido diferido.

Además puede RECORRER todos los módulos/secciones de un sitio de documentación o
de un curso y juntar todo en un solo .txt:

  --recorrer    sigue cada ítem del sidebar/índice lateral (enlaces o botones)
  --siguiente   pulsa "Siguiente / Next / Continuar" hasta llegar al final

Ver README.md para instalación y ejemplos.
"""

import argparse
import hashlib
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urljoin

from playwright.sync_api import sync_playwright, Error as PWError

# ---------------------------------------------------------------------------
# JavaScript que se ejecuta dentro de cada frame
# ---------------------------------------------------------------------------

# Busca (atravesando shadow DOM) elementos que expanden contenido y les asigna
# un id único para luego hacerles clic con Playwright. Devuelve la lista de ids.
JS_FIND_EXPANDERS = r"""
(args) => {
  const { textPattern, skipPattern } = args;
  const reText = new RegExp(textPattern, 'i');
  const reSkip = new RegExp(skipPattern, 'i');
  window.__scrapeSeq = window.__scrapeSeq || 0;

  const all = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);

  // 1) <details> se abren directamente sin clic
  let opened = 0;
  for (const el of all) {
    if (el.tagName === 'DETAILS' && !el.open) { el.open = true; opened++; }
  }

  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };

  // Un enlace que navega a otra página NO se debe pulsar
  const navigates = (el) => {
    const a = el.closest('a[href]');
    if (!a) return false;
    const href = a.getAttribute('href').trim();
    return !(href === '' || href === '#' || (href.startsWith('#') && !/^#[!/]/.test(href)) ||
             href.toLowerCase().startsWith('javascript:'));
  };

  const ids = [];
  const mark = (el, kind) => {
    if (el.dataset.scrapeDone) return;
    if (!visible(el) || navigates(el)) return;
    const label = (el.innerText || el.getAttribute('aria-label') || el.title || '').trim();
    if (reSkip.test(label)) return;
    if (el.closest('form') && (el.type === 'submit')) return;
    el.dataset.scrapeDone = '1';
    const id = String(++window.__scrapeSeq);
    el.dataset.scrapeId = id;
    ids.push({ id, kind, label: label.slice(0, 60) });
  };

  for (const el of all) {
    const tag = el.tagName;
    const role = el.getAttribute('role');

    // 2) Cualquier cosa marcada como colapsada (acordeones, dropdowns, árboles)
    if (el.getAttribute('aria-expanded') === 'false') {
      const pop = (el.getAttribute('aria-haspopup') || '').toLowerCase();
      if (pop === 'listbox' || tag === 'SELECT' || tag === 'INPUT') continue; // selects/combos
      mark(el, 'aria-expanded');
      continue;
    }
    // 3) Pestañas no seleccionadas
    if (role === 'tab' && el.getAttribute('aria-selected') !== 'true') {
      mark(el, 'tab');
      continue;
    }
    // 4) Bootstrap / frameworks comunes
    if (el.matches('[data-toggle="collapse"],[data-bs-toggle="collapse"],[data-toggle="tab"],[data-bs-toggle="tab"],.accordion-button.collapsed,.collapsed[data-target],.collapsed[data-bs-target]')) {
      mark(el, 'collapse');
      continue;
    }
    // 5) Botones/enlaces con texto tipo "ver más", "leer más", "cargar más"...
    const clickable = tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY' || role === 'button' || role === 'link' || el.hasAttribute('onclick');
    if (clickable) {
      const t = (el.innerText || el.getAttribute('aria-label') || '').trim();
      if (t && t.length < 60 && reText.test(t)) mark(el, 'ver-mas');
    }
  }
  return { opened, ids };
}
"""

# Texto de los elementos ocultos (display:none / visibility:hidden), para --ocultos
JS_HIDDEN_TEXT = r"""
(args) => {
  const out = [];
  const skip = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','SVG','HEAD','META','LINK']);
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (skip.has(el.tagName.toUpperCase())) continue;
      if (args.hideSidebar && el.closest('[data-scrape-sidebar]')) continue;
      if (el.shadowRoot) walk(el.shadowRoot);
      const s = getComputedStyle(el);
      if (s.display === 'none' || s.visibility === 'hidden') {
        // solo el nivel más alto oculto, para no repetir
        const p = el.parentElement;
        if (p) { const ps = getComputedStyle(p); if (ps.display === 'none' || ps.visibility === 'hidden') continue; }
        const t = (el.textContent || '').replace(/[ \t]+/g, ' ').trim();
        if (t) out.push(t);
      }
    }
  };
  walk(document);
  return out;
}
"""

# innerText (también dentro de shadow roots abiertos).
#   contentSel  -> si se da, solo el texto de esos elementos
#   hideSidebar -> oculta temporalmente el sidebar detectado para no repetirlo
JS_DEEP_TEXT = r"""
(args) => {
  args = args || {};
  if (!document.body) return '';
  const deepAll = (root, sel) => {
    const out = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(el.shadowRoot, sel));
    return out;
  };
  const restore = [];
  if (args.hideSidebar) {
    for (const el of deepAll(document, '[data-scrape-sidebar]')) {
      restore.push([el, el.style.getPropertyValue('display'), el.style.getPropertyPriority('display')]);
      el.style.setProperty('display', 'none', 'important');
    }
  }
  try {
    let roots = [document.body];
    if (args.contentSel) {
      roots = deepAll(document, args.contentSel);
      roots = roots.filter(r => !roots.some(o => o !== r && o.contains(r)));  // sin anidados
      if (!roots.length) return '';
    }
    const chunks = [];
    for (const root of roots) {
      const text = root.innerText || '';
      chunks.push(text);
      const walk = (node) => {
        for (const el of node.querySelectorAll('*')) {
          if (el.shadowRoot) {
            const t = Array.from(el.shadowRoot.children).map(c => c.innerText || '').join('\n').trim();
            if (t && !text.includes(t.slice(0, 80))) chunks.push(t);
            walk(el.shadowRoot);
          }
        }
      };
      walk(root);
    }
    return chunks.join('\n\n');
  } finally {
    for (const [el, v, p] of restore) {
      if (v) el.style.setProperty('display', v, p); else el.style.removeProperty('display');
    }
  }
}
"""

JS_SCROLL_STEP = r"""
() => {
  const before = document.scrollingElement ? document.scrollingElement.scrollHeight : 0;
  window.scrollBy(0, window.innerHeight * 0.9);
  // también hace scroll en contenedores internos con overflow
  for (const el of document.querySelectorAll('*')) {
    const s = getComputedStyle(el);
    if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
      el.scrollTop = el.scrollTop + el.clientHeight * 0.9;
    }
  }
  const se = document.scrollingElement;
  return { atBottom: se ? (se.scrollTop + window.innerHeight >= se.scrollHeight - 5) : true, height: before };
}
"""

# Detecta el sidebar / índice lateral y lista sus ítems navegables (en orden).
# Marca el contenedor con data-scrape-sidebar y cada ítem con data-scrape-nav=<idx>.
JS_FIND_SIDEBAR = r"""
(args) => {
  const { selector, skipPattern } = args;
  const reSkip = new RegExp(skipPattern, 'i');
  const deepAll = (root, sel) => {
    const out = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(el.shadowRoot, sel));
    return out;
  };
  for (const el of deepAll(document, '[data-scrape-sidebar]')) el.removeAttribute('data-scrape-sidebar');
  for (const el of deepAll(document, '[data-scrape-nav]')) el.removeAttribute('data-scrape-nav');
  if (!document.body) return null;

  const vw = innerWidth, vh = innerHeight;
  const here = location.href.split('#')[0];
  const ITEM_SEL = 'a[href], [role=treeitem], [role=menuitem], [role=link], [role=tab], [role=option], button, li[tabindex], [onclick]';

  const collect = (container) => {
    let els = deepAll(container, ITEM_SEL);
    // quedarse con el ítem más externo (p. ej. <a><span role=link>..</span></a>)
    const set = new Set(els);
    els = els.filter(el => {
      for (let p = el.parentElement; p && p !== container; p = p.parentElement) if (set.has(p)) return false;
      return true;
    });
    const items = [];
    for (const el of els) {
      const text = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
      if (!text || text.length > 200 || reSkip.test(text)) continue;
      let href = null;
      const a = el.closest('a[href]') || (el.tagName === 'A' ? el : null);
      if (a) {
        const raw = a.getAttribute('href').trim();
        if (raw.toLowerCase().startsWith('javascript:') || raw === '#' || raw === '') {
          href = null;
        } else {
          let abs;
          try { abs = new URL(raw, location.href); } catch (e) { continue; }
          if (abs.origin !== location.origin) continue;            // enlaces externos
          const isRoute = /^#[!/]/.test(abs.hash);
          // ancla a una sección de la MISMA página: no es otro módulo
          if (abs.href.split('#')[0] === here && abs.hash && !isRoute) continue;
          href = abs.href;
        }
      } else {
        // botones que solo abren/cierran grupos del árbol no son módulos
        if (el.hasAttribute('aria-expanded') && !el.matches('[role=treeitem],[role=tab]')) continue;
      }
      items.push({ el, text: text.slice(0, 150), href });
    }
    return items;
  };

  let cands;
  if (selector) {
    cands = deepAll(document, selector);
  } else {
    cands = deepAll(document,
      'nav, aside, [role=navigation], [role=tree], [role=tablist][aria-orientation=vertical], ' +
      '[class*="sidebar" i], [id*="sidebar" i], [class*="sidenav" i], [class*="side-nav" i], ' +
      '[class*="toc" i], [id*="toc" i], [class*="outline" i], [class*="lesson" i], ' +
      '[class*="syllabus" i], [class*="curriculum" i], [class*="drawer" i], [class*="menu" i]');
  }

  let best = null, bestItems = [], bestScore = 0;
  for (const c of cands) {
    const r = c.getBoundingClientRect();
    if (!selector) {
      if (r.width === 0 || r.height === 0) continue;     // cerrado / oculto
      if (r.width > vw * 0.5) continue;                  // demasiado ancho: no es lateral
      if (r.height < Math.min(vh * 0.35, 250)) continue; // barra superior, no lateral
    }
    const items = collect(c);
    let score = items.length;
    if (r.left < vw * 0.3 || r.right > vw * 0.7) score *= 1.5;
    if (score >= bestScore && items.length) { best = c; bestItems = items; bestScore = score; }
  }
  if (!best || (!selector && bestItems.length < 3)) return null;

  best.setAttribute('data-scrape-sidebar', '1');
  return bestItems.map((it, i) => {
    it.el.setAttribute('data-scrape-nav', String(i));
    return { idx: i, text: it.text, href: it.href };
  });
}
"""

# Busca el botón "Siguiente / Next / Continuar" (el último visible y habilitado).
JS_FIND_NEXT = r"""
(args) => {
  const re = new RegExp(args.pattern, 'i');
  const deepAll = (root, sel) => {
    const out = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(el.shadowRoot, sel));
    return out;
  };
  for (const el of deepAll(document, '[data-scrape-next]')) el.removeAttribute('data-scrape-next');
  const els = deepAll(document, 'a, button, [role=button], [role=link], input[type=button]');
  let found = null;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (!r.width || !r.height || s.visibility === 'hidden' || s.display === 'none') continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const label = [el.innerText, el.value, el.getAttribute('aria-label'), el.title, el.getAttribute('rel')]
      .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
    if (label && label.length < 80 && re.test(label)) found = el;   // el último gana
  }
  if (!found) return null;
  found.setAttribute('data-scrape-next', '1');
  return (found.innerText || found.getAttribute('aria-label') || 'siguiente').trim().slice(0, 60);
}
"""

TEXT_PATTERN = (
    r"^(\+|…|\.\.\.)$|ver m[aá]s|leer m[aá]s|mostrar m[aá]s|cargar m[aá]s|ver todo|ver todos|"
    r"mostrar todo|ver detalles?|m[aá]s detalles|expandir|desplegar|abrir todo|"
    r"show more|read more|see more|load more|view more|show all|see all|view all|"
    r"expand|more details|show details|view details"
)
# En modo --siguiente / --recorrer también se pulsan los "Continuar" que revelan
# más bloques dentro de una misma lección (típico de cursos tipo Rise/Articulate).
CONTINUE_PATTERN = r"^\s*(continuar|continue|continúa|mostrar siguiente)\s*$"
NEXT_PATTERN = (
    r"^\s*(siguiente|next|pr[oó]ximo|pr[oó]xima|continuar|continue|avanzar|"
    r"siguiente (lecci[oó]n|m[oó]dulo|p[aá]gina|secci[oó]n|tema)|"
    r"next (lesson|module|page|section|topic|chapter)|"
    r"lecci[oó]n siguiente|página siguiente|"
    r"[›»→>]|next\s*[›»→>]|siguiente\s*[›»→>])\s*$|^next$|\bnext\b.*\b(page|lesson|module)\b"
)
# Nunca pulsar nada que parezca peligroso
SKIP_PATTERN = (
    r"cerrar sesi[oó]n|salir|log ?out|sign ?out|eliminar|borrar|delete|remove|"
    r"cancelar suscrip|unsubscribe|pagar|comprar|buy|checkout|enviar|submit|"
    r"aceptar|confirmar|confirm|publicar|post|guardar|save"
)
SIDEBAR_SKIP_PATTERN = (
    r"cerrar sesi[oó]n|log ?out|sign ?out|eliminar|borrar|delete|pagar|comprar|buy|checkout|"
    r"^(\+|-|×|x|close|cerrar|menu|menú|collapse|contraer|ocultar|hide|toggle|search|buscar)$"
)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def log(msg):
    print(msg, flush=True)


def safe_eval(frame, js, arg=None):
    try:
        return frame.evaluate(js, arg) if arg is not None else frame.evaluate(js)
    except PWError:
        return None


def frame_text(frame, content_sel=None, hide_sidebar=False):
    return safe_eval(frame, JS_DEEP_TEXT, {"contentSel": content_sel, "hideSidebar": hide_sidebar}) or ""


def auto_scroll(page, max_steps=60, pause=0.4):
    """Hace scroll hasta el final para disparar lazy-loading / scroll infinito."""
    last_h, stable = -1, 0
    for _ in range(max_steps):
        r = safe_eval(page.main_frame, JS_SCROLL_STEP)
        time.sleep(pause)
        if not r:
            break
        if r["atBottom"]:
            stable = stable + 1 if r["height"] == last_h else 0
            if stable >= 2:
                break
        last_h = r["height"]
    safe_eval(page.main_frame, "() => window.scrollTo(0, 0)")


def snapshot_lines(page):
    lines = set()
    for f in page.frames:
        lines.update(l.strip() for l in frame_text(f).splitlines() if l.strip())
    return lines


def content_signature(page):
    h = hashlib.md5()
    for f in page.frames:
        h.update(frame_text(f, hide_sidebar=True).encode("utf-8", "ignore"))
    return h.hexdigest()


def wait_settled(page, timeout=5):
    for state in ("domcontentloaded", "networkidle"):
        try:
            page.wait_for_load_state(state, timeout=timeout * 1000)
        except PWError:
            pass


def wait_for_change(page, before, timeout=12):
    """Espera a que el contenido cambie respecto a `before` y se estabilice."""
    wait_settled(page, timeout=min(timeout, 8))
    end = time.time() + timeout
    last = None
    while time.time() < end:
        time.sleep(0.5)
        sig = content_signature(page)
        if sig != before:
            if sig == last:
                return True
            last = sig
    return last is not None


def click_locator(loc):
    try:
        loc.scroll_into_view_if_needed(timeout=2000)
        loc.click(timeout=2500)
        return True
    except PWError:
        try:
            loc.evaluate("e => e.click()", timeout=2000)
            return True
        except PWError:
            return False


# ---------------------------------------------------------------------------
# Expansión de elementos interactivos
# ---------------------------------------------------------------------------

def expand_everything(page, rounds, wait, extra_lines, text_pattern=TEXT_PATTERN, quiet=False):
    """
    Repite hasta que no aparezcan más elementos expandibles.
    extra_lines: lista donde se guarda texto que solo aparece temporalmente
    (p. ej. el contenido de una pestaña que luego se oculta al pulsar otra).
    """
    seen = snapshot_lines(page)
    total = 0
    for rnd in range(1, rounds + 1):
        clicked_this_round = 0
        details_opened = 0
        for frame in list(page.frames):
            res = safe_eval(frame, JS_FIND_EXPANDERS,
                            {"textPattern": text_pattern, "skipPattern": SKIP_PATTERN})
            if not res:
                continue
            details_opened += res["opened"]
            for item in res["ids"]:
                loc = frame.locator(f'[data-scrape-id="{item["id"]}"]').first
                if not click_locator(loc):
                    continue
                clicked_this_round += 1
                time.sleep(wait)
                # Captura texto nuevo (contenido de pestañas, paneles efímeros)
                if item["kind"] in ("tab", "aria-expanded"):
                    now = snapshot_lines(page)
                    new = [l for l in now if l not in seen]
                    if new:
                        extra_lines.append((item["label"], new))
                    seen |= now
        total += clicked_this_round
        if not quiet:
            log(f"  ronda {rnd}: {clicked_this_round} clics, {details_opened} <details> abiertos")
        if clicked_this_round == 0 and details_opened == 0:
            break
        auto_scroll(page, max_steps=15, pause=0.3)
    return total


# ---------------------------------------------------------------------------
# Protección contra navegación accidental
# ---------------------------------------------------------------------------

class NavGuard:
    """Bloquea navegaciones del frame principal salvo las que hace el script a propósito."""

    def __init__(self, page):
        self.page = page
        self.url = page.url
        self.free = False
        page.route("**/*", self._handler)

    def _handler(self, route, request):
        if (not self.free and request.is_navigation_request()
                and request.frame == self.page.main_frame
                and request.url.split("#")[0] != self.url.split("#")[0]):
            log(f"  (navegación bloqueada a {request.url[:80]})")
            return route.abort()
        return route.continue_()

    def allow(self):
        self.free = True

    def lock(self):
        self.free = False
        self.url = self.page.url

    def remove(self):
        try:
            self.page.unroute("**/*", self._handler)
        except PWError:
            pass


# ---------------------------------------------------------------------------
# Extracción de texto
# ---------------------------------------------------------------------------

def collect_text(page, extra_lines, include_hidden, content_sel=None, hide_sidebar=False):
    """Devuelve el texto de la página actual (frames, pestañas, ocultos)."""
    parts = []
    frames = page.frames
    texts = [(f, frame_text(f, content_sel, hide_sidebar).strip()) for f in frames]
    if content_sel and not any(t for _, t in texts):
        log(f"  (aviso: '{content_sel}' no encontró nada; se usa toda la página)")
        texts = [(f, frame_text(f, None, hide_sidebar).strip()) for f in frames]

    present = set()
    for i, (f, t) in enumerate(texts):
        if not t:
            continue
        if i > 0:
            parts += ["", "-" * 80, f"[IFRAME] {f.url}", "-" * 80]
        parts.append(t)
        present.update(l.strip() for l in t.splitlines())

    # Contenido que apareció al pulsar pestañas/paneles pero ya no está visible
    extras = []
    for label, lines in extra_lines:
        missing = [l for l in lines if l not in present]
        if missing:
            extras.append(f"\n## {label or '(sin etiqueta)'}\n" + "\n".join(missing))
            present.update(missing)
    if extras:
        parts += ["", "=" * 80, "CONTENIDO DE PESTAÑAS / PANELES (no visible al final)", "=" * 80]
        parts += extras

    if include_hidden:
        hidden = []
        for f in frames:
            for t in safe_eval(f, JS_HIDDEN_TEXT, {"hideSidebar": hide_sidebar}) or []:
                if t not in present and len(t) > 2:
                    hidden.append(t)
                    present.add(t)
        if hidden:
            parts += ["", "=" * 80, "TEXTO OCULTO EN EL HTML", "=" * 80, *hidden]

    return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()


def prepare_and_extract(page, args, hide_sidebar=False, text_pattern=TEXT_PATTERN, quiet=True):
    auto_scroll(page, max_steps=40, pause=0.3)
    extra = []
    n = expand_everything(page, args.rondas, args.espera, extra, text_pattern, quiet=quiet)
    return collect_text(page, extra, args.ocultos, args.contenido, hide_sidebar), n


def header(url, title, extra=""):
    return "\n".join([
        f"URL: {url}",
        f"Título: {title}",
        f"Extraído: {datetime.now():%Y-%m-%d %H:%M:%S}",
        *( [extra] if extra else [] ),
        "=" * 80,
        "",
    ])


def module_block(i, total, name, url, body):
    bar = "#" * 80
    return f"\n\n{bar}\n[{i}/{total}] {name}\nURL: {url}\n{bar}\n\n{body}\n"


def remove_repeated_lines(bodies, min_modules=3, ratio=0.8):
    """Quita líneas que se repiten en casi todos los módulos (cabeceras, pies, botones)."""
    if len(bodies) < min_modules:
        return bodies
    counts = Counter()
    for b in bodies:
        counts.update(set(l.strip() for l in b.splitlines() if l.strip()))
    limit = max(min_modules, int(len(bodies) * ratio))
    common = {l for l, c in counts.items() if c >= limit}
    if not common:
        return bodies
    out = []
    for b in bodies:
        lines = [l for l in b.splitlines() if l.strip() not in common]
        out.append(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())
    return out


class Writer:
    """Va escribiendo el .txt módulo a módulo (por si algo falla a mitad)."""

    def __init__(self, path, head):
        self.path = path
        self.head = head
        self.modules = []  # (name, url, body)
        self.path.write_text(head, encoding="utf-8")

    def add(self, name, url, body):
        self.modules.append((name, url, body))
        with self.path.open("a", encoding="utf-8") as f:
            f.write(module_block(len(self.modules), "?", name, url, body))

    def finalize(self, dedupe):
        bodies = [b for _, _, b in self.modules]
        if dedupe:
            bodies = remove_repeated_lines(bodies)
        total = len(self.modules)
        index = "ÍNDICE\n" + "\n".join(f"  {i}. {n}" for i, (n, _, _) in enumerate(self.modules, 1))
        text = self.head + index + "".join(
            module_block(i, total, n, u, b) for i, ((n, u, _), b) in enumerate(zip(self.modules, bodies), 1))
        self.path.write_text(text, encoding="utf-8")
        return text


# ---------------------------------------------------------------------------
# Recorrido de módulos
# ---------------------------------------------------------------------------

def find_sidebar(page, selector):
    """Busca el sidebar en todos los frames. Devuelve (frame, items) o (None, [])."""
    best = (None, [])
    for f in page.frames:
        items = safe_eval(f, JS_FIND_SIDEBAR, {"selector": selector, "skipPattern": SIDEBAR_SKIP_PATTERN})
        if items and len(items) > len(best[1]):
            best = (f, items)
    return best


def item_key(item):
    href = item.get("href")
    if href:
        p = urlparse(href)
        keep_hash = p.fragment.startswith(("/", "!"))
        return href if keep_hash else href.split("#")[0]
    return ("click", item["text"])


def url_key(url):
    p = urlparse(url)
    return url if p.fragment.startswith(("/", "!")) else url.split("#")[0]


def go_to_item(page, guard, selector, target, args):
    """Navega al ítem `target` del sidebar (por URL o haciendo clic)."""
    before = content_signature(page)
    frame, items = find_sidebar(page, selector)
    href = target.get("href")

    # Enlace normal en el frame principal -> navegar directamente (lo más fiable)
    if href and frame == page.main_frame and not urlparse(href).fragment.startswith(("/", "!")):
        if url_key(page.url) == url_key(href):
            return True
        guard.allow()
        try:
            page.goto(href, wait_until="domcontentloaded", timeout=60000)
        except PWError as e:
            log(f"  ✗ no se pudo abrir {href}: {e.message.splitlines()[0]}")
            guard.lock()
            return False
        wait_settled(page, 8)
        guard.lock()
        time.sleep(args.espera)
        return True

    if not frame:
        log("  ✗ ya no encuentro el sidebar")
        return False

    # Buscar el mismo ítem en el sidebar actual: por href, luego por texto, luego por posición
    match = None
    if href:
        match = next((it for it in items if it.get("href") == href), None)
    if not match:
        match = next((it for it in items if it["text"] == target["text"]), None)
    if not match and target["idx"] < len(items):
        match = items[target["idx"]]
    if not match:
        log(f"  ✗ no encuentro «{target['text'][:50]}» en el sidebar")
        return False

    guard.allow()
    ok = click_locator(frame.locator(f'[data-scrape-nav="{match["idx"]}"]').first)
    if ok:
        wait_for_change(page, before, timeout=max(6, args.espera * 20))
    guard.lock()
    time.sleep(args.espera)
    return ok


def crawl_sidebar(page, guard, args, writer):
    log("Abriendo grupos colapsados del sidebar...")
    expand_everything(page, args.rondas, args.espera, [], quiet=True)
    frame, items = find_sidebar(page, args.sidebar)
    if not items:
        log("✗ No se detectó ningún sidebar con módulos. Prueba con --sidebar \"<selector CSS>\" "
            "o con --siguiente. Se extrae solo la página actual.")
        body, _ = prepare_and_extract(page, args)
        writer.add(page.title() or page.url, page.url, body)
        return

    # Quitar duplicados conservando el orden
    seen, targets = set(), []
    for it in items:
        k = item_key(it)
        if k not in seen:
            seen.add(k)
            targets.append(it)

    where = "frame principal" if frame == page.main_frame else f"iframe {frame.url[:60]}"
    log(f"Sidebar detectado en {where}: {len(targets)} módulos")
    for it in targets[:10]:
        log(f"   · {it['text'][:70]}")
    if len(targets) > 10:
        log(f"   · ... y {len(targets) - 10} más")

    # Si el sidebar es de enlaces y la página actual no está entre ellos, se incluye primero
    seen_bodies = set()
    if (frame == page.main_frame and all(t.get("href") for t in targets)
            and url_key(page.url) not in {item_key(t) for t in targets}):
        body, _ = prepare_and_extract(page, args, hide_sidebar=True)
        seen_bodies.add(hashlib.md5(body.encode()).hexdigest())
        writer.add(page.title() or "(página inicial)", page.url, body)

    targets = targets[: args.max_paginas]
    pattern = CONTINUE_PATTERN + "|" + TEXT_PATTERN
    for i, t in enumerate(targets, 1):
        log(f"[{i}/{len(targets)}] {t['text'][:70]}")
        if not go_to_item(page, guard, args.sidebar, t, args):
            continue
        body, n = prepare_and_extract(page, args, hide_sidebar=True, text_pattern=pattern)
        h = hashlib.md5(body.encode()).hexdigest()
        if h in seen_bodies:
            log("    (contenido idéntico a un módulo anterior; se omite)")
            continue
        seen_bodies.add(h)
        writer.add(t["text"], page.url, body)
        log(f"    ✔ {len(body):,} caracteres, {n} elementos expandidos")


JS_HEADING = r"""
() => {
  const h = [...document.querySelectorAll('h1, h2, [role=heading]')]
    .find(e => e.getBoundingClientRect().height > 0 && e.innerText.trim());
  return { h: h ? h.innerText.replace(/\s+/g, ' ').trim().slice(0, 100) : '',
           n: document.body ? document.body.innerText.length : 0 };
}
"""


def current_heading(page):
    """Primer encabezado visible del frame con más texto (el contenido real)."""
    best = ("", -1)
    for f in page.frames:
        r = safe_eval(f, JS_HEADING)
        if r and r["h"] and r["n"] > best[1]:
            best = (r["h"], r["n"])
    return best[0]


def crawl_next(page, guard, args, writer):
    seen_bodies = set()
    pattern = CONTINUE_PATTERN + "|" + TEXT_PATTERN
    for i in range(1, args.max_paginas + 1):
        body, n = prepare_and_extract(page, args, text_pattern=pattern)
        h = hashlib.md5(body.encode()).hexdigest()
        if h in seen_bodies:
            log("El contenido ya no cambia: fin del recorrido.")
            break
        seen_bodies.add(h)
        name = current_heading(page) or page.title() or f"Página {i}"
        writer.add(name, page.url, body)
        log(f"[{i}] {name[:70]}  ✔ {len(body):,} caracteres")

        # Buscar "Siguiente" en cualquier frame
        clicked = False
        before = content_signature(page)
        for f in page.frames:
            label = safe_eval(f, JS_FIND_NEXT, {"pattern": NEXT_PATTERN})
            if not label:
                continue
            log(f"    → pulsando «{label}»")
            guard.allow()
            clicked = click_locator(f.locator('[data-scrape-next="1"]').first)
            if clicked:
                wait_for_change(page, before, timeout=max(6, args.espera * 20))
            guard.lock()
            break
        if not clicked:
            log("No hay más botón «Siguiente»: fin del recorrido.")
            break
        time.sleep(args.espera)


# ---------------------------------------------------------------------------

def default_filename(title, url):
    base = title or urlparse(url).netloc + urlparse(url).path
    base = re.sub(r"[^\w\-. ]+", "_", base, flags=re.UNICODE).strip(" ._")[:80] or "pagina"
    return f"{base}_{datetime.now():%Y%m%d_%H%M%S}.txt"


def find_tab(context, url):
    target = url.rstrip("/").split("#")[0]
    for p in context.pages:
        if p.url.rstrip("/").split("#")[0] == target:
            return p
    return None


def main():
    ap = argparse.ArgumentParser(description="Extrae todo el texto de una página web a .txt")
    ap.add_argument("url")
    ap.add_argument("-o", "--salida", help="Archivo .txt de salida (por defecto: título + fecha)")
    ap.add_argument("--cdp", help="Conectarse a un Chrome abierto, p. ej. http://localhost:9222")
    ap.add_argument("--perfil", default="perfil_navegador",
                    help="Carpeta del perfil persistente (modo por defecto)")
    ap.add_argument("--sin-pausa", action="store_true",
                    help="No esperar Enter antes de extraer (útil si la sesión ya está guardada)")
    ap.add_argument("--headless", action="store_true", help="Sin ventana (solo con sesión ya guardada)")
    ap.add_argument("--rondas", type=int, default=8, help="Máx. rondas de expansión (def. 8)")
    ap.add_argument("--espera", type=float, default=0.35, help="Segundos tras cada clic (def. 0.35)")
    ap.add_argument("--ocultos", action="store_true",
                    help="Incluir también texto oculto en el HTML (display:none)")
    g = ap.add_argument_group("recorrer varios módulos")
    g.add_argument("--recorrer", action="store_true",
                   help="Recorrer cada ítem del sidebar / índice lateral y juntar todo")
    g.add_argument("--siguiente", action="store_true",
                   help="Avanzar pulsando 'Siguiente/Next/Continuar' hasta el final")
    g.add_argument("--sidebar", metavar="CSS",
                   help="Selector CSS del sidebar si no se detecta solo (implica --recorrer)")
    g.add_argument("--contenido", metavar="CSS",
                   help="Selector CSS del área de contenido (p. ej. 'main', 'article')")
    g.add_argument("--max-paginas", type=int, default=300, help="Máximo de módulos (def. 300)")
    g.add_argument("--con-repetidos", action="store_true",
                   help="No quitar líneas repetidas en todos los módulos (cabeceras, pies)")
    args = ap.parse_args()
    if args.sidebar:
        args.recorrer = True
    if args.recorrer and args.siguiente:
        ap.error("usa --recorrer o --siguiente, no ambos")

    with sync_playwright() as pw:
        opened_new_page = False
        if args.cdp:
            browser = pw.chromium.connect_over_cdp(args.cdp)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = find_tab(context, args.url)
            if page:
                log("Usando la pestaña ya abierta.")
            else:
                page = context.new_page()
                opened_new_page = True
                page.goto(args.url, wait_until="domcontentloaded", timeout=60000)
        else:
            context = pw.chromium.launch_persistent_context(
                args.perfil, headless=args.headless, viewport={"width": 1400, "height": 900})
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(args.url, wait_until="domcontentloaded", timeout=60000)
            if not args.sin_pausa and not args.headless:
                input("\n>> Si hace falta, inicia sesión en la ventana y navega a la página.\n"
                      ">> (Para --recorrer, deja el sidebar/índice ABIERTO y visible.)\n"
                      ">> Presiona ENTER aquí cuando la página esté lista... ")

        wait_settled(page, 15)
        url = page.url
        title = page.title() or ""

        # Cierra pestañas emergentes que abra algún clic
        context.on("page", lambda p: p.close() if p != page else None)
        guard = NavGuard(page)
        log(f"Página: {url}")

        out = Path(args.salida or default_filename(title, url))
        try:
            if args.recorrer or args.siguiente:
                mode = "sidebar" if args.recorrer else "botón Siguiente"
                writer = Writer(out, header(url, title, f"Modo: recorrido por {mode}"))
                try:
                    if args.recorrer:
                        crawl_sidebar(page, guard, args, writer)
                    else:
                        crawl_next(page, guard, args, writer)
                except KeyboardInterrupt:
                    log("\nInterrumpido: se guarda lo recopilado hasta ahora.")
                text = writer.finalize(dedupe=not args.con_repetidos)
                log(f"\n✔ {len(writer.modules)} módulos guardados en: {out.resolve()}  "
                    f"({len(text):,} caracteres)")
            else:
                log("Haciendo scroll y expandiendo elementos interactivos...")
                body, n = prepare_and_extract(page, args, quiet=False)
                log(f"Total de elementos pulsados: {n}")
                text = header(url, title) + body + "\n"
                out.write_text(text, encoding="utf-8")
                log(f"\n✔ Guardado: {out.resolve()}  ({len(text):,} caracteres)")
        finally:
            guard.remove()
            if args.cdp:
                if opened_new_page:
                    page.close()
                # Solo se desconecta; no cierra tu Chrome
            else:
                context.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
