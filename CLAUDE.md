# CLAUDE.md

Scraper en Python + Playwright que extrae todo el texto de una página web (con sesión iniciada) a un `.txt`, abriendo antes los elementos interactivos. También puede recorrer todos los módulos de un sitio de documentación o curso (p. ej. AWS Skill Builder) y juntarlos en un solo archivo.

## Estructura

- `scrape.py`: todo el código, en un solo archivo.
- `README.md`: instalación y uso para el usuario final. **Mantenerlo sincronizado** cuando se agreguen o cambien opciones de la CLI.
- `requirements.txt`: solo `playwright`.
- `.venv/`: entorno virtual (no versionar).
- `perfil_navegador/`: perfil persistente de Chromium con las sesiones del usuario. **Contiene cookies y no se versiona ni se comparte.**

## Comandos

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
sudo .venv/bin/playwright install-deps chromium   # librerías del sistema (WSL/Linux)

.venv/bin/python scrape.py "<url>"                  # página única
.venv/bin/python scrape.py "<url>" --recorrer       # todos los módulos del sidebar
.venv/bin/python scrape.py "<url>" --siguiente      # avanza con "Siguiente/Next/Continuar"
.venv/bin/python scrape.py "<url>" --cdp http://localhost:9222   # usa un Chrome ya abierto
.venv/bin/python -m py_compile scrape.py            # chequeo rápido de sintaxis
```

## Arquitectura de `scrape.py`

- **Constantes `JS_*`**: funciones JavaScript que se ejecutan en cada frame con `frame.evaluate`. Todas recorren también el shadow DOM abierto, mediante `walk` o `deepAll`.
  - `JS_FIND_EXPANDERS`: abre los `<details>` y marca con `data-scrape-id` los elementos a pulsar: `aria-expanded="false"`, pestañas, colapsables de Bootstrap y botones de tipo "ver más".
  - `JS_FIND_SIDEBAR`: puntúa los contenedores candidatos y marca el elegido con `data-scrape-sidebar` y sus ítems con `data-scrape-nav`.
  - `JS_FIND_NEXT`: marca el botón "Siguiente" con `data-scrape-next`.
  - `JS_DEEP_TEXT`: obtiene el `innerText`. Acepta `contentSel` y `hideSidebar`, que oculta el sidebar temporalmente.
- **Patrón de clics**: el JS marca los elementos con atributos `data-scrape-*` y Python los pulsa con `frame.locator(...)` usando `click_locator`. Si el clic real falla, recurre a `el.click()`.
- **`NavGuard`**: bloquea las navegaciones del frame principal para que un clic accidental no saque al script de la página. Durante una navegación intencional se llama a `allow()` y después a `lock()`.
- **Recorrido**:
  - `crawl_sidebar`: si el ítem es un enlace normal del frame principal, usa `goto`; si no, hace clic.
  - `crawl_next`: pulsa "Siguiente" en cada paso.
  - Ambos usan `wait_for_change`, que compara una firma MD5 del contenido para saber cuándo cambió la página.
- **`Writer`**: escribe el `.txt` a medida que avanza, para no perder el progreso. Al final lo reescribe con el índice y quita las líneas repetidas en al menos el 80 % de los módulos (`remove_repeated_lines`).

## Convenciones

- La CLI, los mensajes, los comentarios y el README están **en español**.
- **Seguridad de los clics**: nunca pulsar enlaces que lleven a otra página fuera del recorrido intencional. Respetar `SKIP_PATTERN` y `SIDEBAR_SKIP_PATTERN` (cerrar sesión, eliminar, pagar, enviar, guardar…). Si se agregan patrones de clic nuevos, comprobar que no choquen con ellos.
- En modo CDP no se cierra el Chrome del usuario; solo se cierra la pestaña si la abrió el script.
- Usar siempre `safe_eval` para evaluar JS, porque los frames pueden desaparecer durante una navegación.

## Pruebas

No hay suite automatizada. Para probar, crear páginas HTML locales que imiten cada caso:
- Documentación con sidebar de enlaces y grupos colapsados.
- Curso dentro de un iframe con rutas `#/lessons/N` y botones "CONTINUE" o "Next lesson".
- Sidebar hecho de `role=treeitem` sin enlaces.
- Página única con `<details>`, pestañas, "Ver más", shadow DOM y lazy-load.

Servirlas con `python3 -m http.server` y ejecutar el script con `--headless --perfil <carpeta temporal>`.

- Los HTML de prueba deben incluir `<meta charset="utf-8">`. Sin ese meta, "más" se lee como "mÃ¡s" y los patrones no coinciden.
- Si faltan librerías del sistema y no hay `sudo`, descargarlas sin instalar con `apt-get download libnspr4 libnss3 libasound2t64`, extraerlas con `dpkg -x` y apuntar `LD_LIBRARY_PATH` a la carpeta extraída.
