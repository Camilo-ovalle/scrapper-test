# Scraper de texto de páginas web

Script en Python (Playwright) que toma una URL —incluso de páginas donde necesitas tener sesión iniciada—, **abre todos los elementos interactivos** (colapsables, acordeones, pestañas, `<details>`, botones "ver más"…) y guarda **todo el texto** en un archivo `.txt`.

---

## Instalación

Requisitos: Python 3.9+ en Linux / WSL / macOS / Windows.

```bash
cd /ruta/a/scrapping

# 1. Crear y activar entorno virtual
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 2. Instalar dependencias de Python
pip install -r requirements.txt

# 3. Descargar Chromium para Playwright
playwright install chromium

# 4. (Solo Linux / WSL) Instalar librerías del sistema que necesita Chromium
sudo .venv/bin/playwright install-deps chromium
```

> Si al ejecutar ves un error como `libnspr4.so: cannot open shared object file`, te falta el paso 4.

---

## Uso

### Modo 1 — Perfil persistente (recomendado)

```bash
.venv/bin/python scrape.py "https://sitio.com/pagina"
```

1. Se abre una ventana de Chromium con la URL.
2. **La primera vez**, inicia sesión en esa ventana y navega a la página que quieres.
3. Vuelve a la terminal y presiona **ENTER**.
4. El script expande todo y guarda el `.txt`.

La sesión queda guardada en la carpeta `perfil_navegador/`, así que las siguientes veces puedes ir directo:

```bash
# Sin pausa (la sesión ya está guardada)
.venv/bin/python scrape.py "https://sitio.com/pagina" --sin-pausa

# Sin ventana visible
.venv/bin/python scrape.py "https://sitio.com/pagina" --headless
```

### Modo 2 — Conectarse a un Chrome ya abierto (CDP)

Útil si quieres extraer exactamente la pestaña que estás viendo.

1. Cierra Chrome y ábrelo con depuración remota y un perfil dedicado
   (las versiones recientes de Chrome no permiten depurar el perfil principal):

   **Windows (PowerShell):**
   ```powershell
   & "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="C:\chrome-scraper"
   ```
   **Linux / macOS:**
   ```bash
   google-chrome --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-scraper"
   ```

2. Inicia sesión y abre la página en ese Chrome.
3. Ejecuta:
   ```bash
   .venv/bin/python scrape.py "https://sitio.com/pagina" --cdp http://localhost:9222
   ```

Si ya hay una pestaña abierta con esa URL, el script usa esa misma pestaña; si no, abre una nueva (y la cierra al terminar). Tu Chrome **no** se cierra.

> **WSL + Chrome en Windows:** `localhost` solo funciona si WSL usa red en modo *mirrored* (`networkingMode=mirrored` en `%UserProfile%\.wslconfig`). Si no, usa la IP de Windows: `--cdp http://$(ip route | awk '/default/ {print $3}'):9222`.

---

## Recorrer todos los módulos de una sola vez

Para sitios de documentación o cursos (p. ej. AWS Skill Builder) que dividen el contenido en módulos/lecciones en un **sidebar o índice lateral**, el script puede pasar por cada uno y juntar todo en **un solo `.txt`**.

### Opción A — `--recorrer` (sigue el sidebar)

```bash
.venv/bin/python scrape.py "https://docs.sitio.com/intro" --recorrer -o documentacion.txt
```

- Detecta automáticamente el sidebar (también dentro de iframes, como en los reproductores de cursos).
- Abre los grupos colapsados del sidebar para encontrar todos los módulos.
- Visita cada módulo en orden. Si es un enlace, lo abre; si es un botón o una lección de la app, le hace clic.
- En cada módulo hace scroll, expande todo (incluidos los botones **"Continuar / Continue"** que revelan más bloques) y extrae el texto **sin repetir el sidebar**.
- Ignora enlaces externos y anclas a secciones de la misma página.

Si no detecta el sidebar correcto, indícalo con un selector CSS (clic derecho → *Inspeccionar* sobre el menú lateral):

```bash
.venv/bin/python scrape.py "https://sitio.com/curso" --sidebar "nav.course-outline"
```

### Opción B — `--siguiente` (pulsa "Siguiente")

Para cursos donde las lecciones se desbloquean en orden o no hay sidebar:

```bash
.venv/bin/python scrape.py "https://sitio.com/curso/leccion-1" --siguiente -o curso.txt
```

Extrae la página actual, pulsa **Siguiente / Next / Next lesson / Continuar / →**, espera a que cambie el contenido y repite hasta que no haya más botón o el contenido deje de cambiar.

### Formato del archivo resultante

```
URL: ...
Título: ...
Modo: recorrido por sidebar
================================================================================
ÍNDICE
  1. Introducción
  2. Instalación
  ...

################################################################################
[1/12] Introducción
URL: https://docs.sitio.com/intro
################################################################################

(texto del módulo)
```

- Las líneas que se repiten en casi todos los módulos (cabecera, pie, "Anterior/Siguiente") se eliminan automáticamente. Usa `--con-repetidos` para conservarlas.
- El archivo se va escribiendo módulo a módulo. Si interrumpes con **Ctrl+C**, se guarda lo recopilado hasta ese momento.

### Consejos para cursos (Skill Builder y similares)

- Antes de presionar ENTER, **abre el curso en el reproductor** y deja el **índice de lecciones visible**. Si está oculto tras un botón ☰, ábrelo.
- Si el contenido tarda en cargar, sube la espera: `--espera 1`.
- Si el sidebar trae también header o menú, limita la extracción al área de contenido con `--contenido "main"` (o el selector que corresponda).
- Si las lecciones están bloqueadas hasta completar la anterior, usa `--siguiente` en vez de `--recorrer`.

---

## Opciones

| Opción | Descripción |
|---|---|
| `url` | URL de la página (obligatoria) |
| `-o`, `--salida ARCHIVO` | Nombre del `.txt` de salida. Por defecto: `<título>_<fecha>.txt` |
| `--cdp URL` | Conectarse a un Chrome abierto (p. ej. `http://localhost:9222`) |
| `--perfil CARPETA` | Carpeta del perfil persistente (por defecto `perfil_navegador`) |
| `--sin-pausa` | No esperar ENTER antes de extraer |
| `--headless` | Ejecutar sin ventana (requiere sesión ya guardada) |
| `--rondas N` | Máximo de pasadas de expansión (por defecto 8) |
| `--espera SEG` | Segundos de espera después de cada clic (por defecto 0.35). Súbelo en páginas lentas |
| `--ocultos` | Incluir también texto oculto en el HTML (`display:none`) |
| `--recorrer` | Recorrer todos los módulos del sidebar y juntarlos en un archivo |
| `--siguiente` | Avanzar pulsando "Siguiente / Next / Continuar" hasta el final |
| `--sidebar CSS` | Selector CSS del sidebar si no se detecta solo (implica `--recorrer`) |
| `--contenido CSS` | Extraer solo esta área de cada página (p. ej. `main`, `article`) |
| `--max-paginas N` | Máximo de módulos a recorrer (por defecto 300) |
| `--con-repetidos` | No eliminar las líneas repetidas en todos los módulos |

Ejemplo completo:

```bash
.venv/bin/python scrape.py "https://sitio.com/curso/leccion-1" -o leccion1.txt --espera 0.6 --ocultos
```

---

## Qué hace

1. **Scroll automático** hasta el final para cargar contenido diferido / scroll infinito.
2. **Expansión en rondas** hasta que no aparece nada nuevo:
   - `<details>` cerrados
   - Elementos con `aria-expanded="false"` (acordeones, colapsables, menús, árboles)
   - Pestañas (`role="tab"`): pulsa cada una y guarda su contenido aunque luego se oculte
   - Colapsables de Bootstrap (`data-toggle` / `data-bs-toggle`)
   - Botones con texto tipo *ver más, leer más, mostrar más, cargar más, expandir, show more, read more, load more…*
   - Atraviesa **shadow DOM** e **iframes**
3. **Extrae el texto** y lo guarda en `.txt` con encabezado (URL, título, fecha), seguido de:
   - Texto principal de la página
   - Texto de cada iframe
   - Contenido de pestañas/paneles que no quedó visible al final
   - Texto oculto (solo con `--ocultos`)

### Seguridad

- **No pulsa enlaces** que llevan a otra página y **bloquea cualquier navegación** accidental.
- **Ignora botones peligrosos**: cerrar sesión, eliminar, borrar, pagar, comprar, enviar, confirmar, guardar, publicar…
- Cierra automáticamente las pestañas emergentes.

---

## Problemas comunes

| Problema | Solución |
|---|---|
| `error while loading shared libraries` | Ejecuta `sudo .venv/bin/playwright install-deps chromium` |
| No se abre la ventana en WSL | Necesitas WSLg (Windows 11). Alternativa: usa el modo `--cdp` con Chrome de Windows |
| `connect ECONNREFUSED` con `--cdp` | Chrome no se abrió con `--remote-debugging-port=9222`, o en WSL hay que usar la IP de Windows |
| Falta contenido | Sube `--espera` y `--rondas`, o añade `--ocultos` |
| Tarjetas que solo muestran texto al pasar el mouse | Suelen salir igual; si no, usa `--ocultos` |
| Me pide iniciar sesión cada vez | Usa siempre la misma carpeta `--perfil` |
| `No se detectó ningún sidebar` | Deja el índice visible antes de ENTER, o pásalo con `--sidebar "<selector>"`, o usa `--siguiente` |
| Detectó el menú equivocado | Indica el correcto con `--sidebar "<selector>"` |
| Módulos con contenido de la lección anterior | Sube `--espera` (p. ej. `1` o `2`) |
