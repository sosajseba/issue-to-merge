# issue-to-merge

[![test](https://github.com/sosajseba/issue-to-merge/actions/workflows/test.yml/badge.svg)](https://github.com/sosajseba/issue-to-merge/actions/workflows/test.yml)
[![Licencia: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/sosajseba/issue-to-merge/blob/main/LICENSE)
![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)

[Read in English](https://github.com/sosajseba/issue-to-merge/blob/main/README.md)

**Entrega con controles para agentes de código.** De un issue a un pull
request mergeado, detrás de controles que fallan cerrados y que ningún agente
puede esquivar con argumentos.

<p align="center">
  <img src="https://raw.githubusercontent.com/sosajseba/issue-to-merge/main/docs/demo/circuit.svg" alt="itm en una terminal: una rama de trabajo, un commit que los hooks rechazan porque tiene un token, el commit corregido, el push con su pull request, un merge rechazado mientras corre el CI, el CI en verde y el merge" width="100%">
</p>

<sub>Grabado con el <code>itm</code> real, contra un remoto local y una API de GitHub falsa:
<code>python docs/demo/demo.py</code> la vuelve a dibujar, y una prueba la mantiene al día.</sub>

## Por qué

Los agentes de código ya escriben buen código. Lo riesgoso es todo lo que
viene después del código: la rama, el commit, el push, el pull request, el CI
y el merge. Una regla escrita en un prompt es una sugerencia: una sesión larga
la olvida, y un modelo seguro de sí mismo la discute.

issue-to-merge saca esas reglas del prompt y las pone en hooks de git y en una
herramienta de línea de comandos. **Si el próximo paso está permitido lo
decide la herramienta, no el modelo.** Los mismos controles valen para todo
agente y toda persona, cada vez.

## Qué hace

- **Hooks de git que fallan cerrados.** Identidad, solo ramas de trabajo
  (nunca un commit en `main`), sin credenciales ni rutas locales de la máquina
  en el contenido, en los mensajes de commit ni en el texto de un pull request,
  ni frases que nombren a la carpeta de trabajo como repo padre (también en
  otro idioma: sumás las tuyas en `catalog/leak-phrases.tsv`). Cuando un
  control no puede decidir, rechaza.
- **Un merge con controles.** `itm merge` solo mergea un pull request que es
  tuyo, cuyo head es el commit que pusheaste, con todas las corridas del CI en
  verde y la rama al día. Los cambios a `.github/`, permisos, secretos o
  infraestructura los mergea una persona, igual que las rutas que reserves por
  repo en `catalog/reserved.tsv`. Un repo que figura en `catalog/mutations.tsv`
  pide además una corrida de `itm mutate`, con todas las mutaciones en rojo,
  sobre el head. Una supresión de un control que el pull request agrega
  (`eslint-disable`, `@ts-ignore`, `# noqa`, `//nolint` y similares, más las
  tuyas en `catalog/suppressions.tsv`) va a una persona, salvo que lleve su
  motivo en la misma línea: los agentes copian las excepciones que leen. Un
  repo puede traer esas filas él mismo, en su
  `.itm/catalog/`, para toda carpeta de trabajo que lo clone: las de la
  carpeta solo le suman. Cada merge queda anotado, e `itm autopilot summary` dice si
  lo que se mergeó sin una persona acertó: reversiones, bugs que causó,
  vueltas de CI, tiempo hasta el merge.
- **Custodia de credenciales.** El token de GitHub vive en el almacén del
  sistema operativo (Administrador de credenciales de Windows, el Llavero de
  macOS, `systemd-creds` en Linux) y se lee dentro del proceso de la herramienta. Ningún comando lo
  imprime; el agente nunca lo ve.
- **Máscara de secretos.** Los archivos de configuración, los diffs de los
  pull requests y el estado de Terraform se muestran con una máscara por lista
  blanca: el agente lee la forma, no los secretos.
- **Mutaciones.** `itm mutate` prueba que un test detecta el cambio que tiene
  que detectar, y después restaura el archivo byte a byte.
- **Sesiones en paralelo.** Un worktree por issue y, si el repo la tiene, una
  instancia del entorno local por worktree (base de datos, puertos), para que
  varios agentes trabajen en el mismo repo sin pisarse. Ver
  [docs/instances.es.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/instances.es.md).
- **Evidencia.** `itm verify` captura un cambio de interfaz en un navegador
  real (con control de accesibilidad), `itm measure` la carga de un sitio, e
  `itm usage` los tokens que consumió cada modelo.
- **Un autopiloto.** `itm autopilot` toma los issues que aprobás y corre una
  sesión de un agente por issue, hasta un pull request en verde o hasta el
  merge, detrás de los mismos controles, con pausa y corte, los lanzadores y
  programadores de los tres sistemas, y un lanzador definido por comandos para
  la aplicación de terminal en la que trabajás. Su hook de permisos niega lo que
  una sesión nunca hace sola, más los comandos que listes en
  `catalog/autopilot-deny.tsv`. Sus commits y pull requests llevan el
  trailer `Autopilot-Session: <repo>@<n>`, así los distinguís de los tuyos.
  Las sesiones que abrís a mano con el mismo lanzador se siguen con
  `itm sessions watch`, corriendo en segundo plano mientras trabajan: una
  línea por cambio de estado (pide permiso, espera a la persona, trabajando,
  quieta...), nunca lo que dice la pantalla; una sesión que termina con
  `itm sessions finish` se informa terminada y se le cierra la pestaña. Ver
  [docs/autopilot.es.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.es.md).

Anda con cualquier agente que lea `AGENTS.md`: Claude Code, Codex, Grok
Build, Cursor, Copilot y otros. El autopiloto e `itm sessions watch` lanzan y
siguen sesiones de Claude Code, de Codex y de Grok Build; lo que Codex todavía
no tiene (un precio, el tope semanal, el clasificador de `itm merge`) está en
[docs/autopilot.es.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.es.md#codex),
con sus sesiones manuales abiertas con `itm codex`,
y lo que no tiene Grok Build (el clasificador de `itm merge`, los servidores
MCP de los plugins, el modo auto de Claude Code en una sesión manual) en
[docs/autopilot.es.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.es.md#grok-build). Python 3.8+ solo con la biblioteca estándar: no hay nada que
instalar aparte de git y Python. El CI lo prueba en Linux, macOS y Windows.

## Instalación

Desde [PyPI](https://pypi.org/project/issue-to-merge/):

```sh
pipx install issue-to-merge
# o
uv tool install issue-to-merge
```

Quedan dos comandos: `issue-to-merge` y su forma corta, `itm`.

Anda en Linux, macOS y Windows. El token de GitHub lo guarda el sistema
operativo: en Linux necesita systemd 256 o más nuevo (`systemd-creds`); en
macOS va al Llavero de inicio de sesión; en Windows, al Administrador de
credenciales. Para probarlo por primera vez en una Mac:
[docs/macos.es.md](https://github.com/sosajseba/issue-to-merge/blob/main/docs/macos.es.md).

## Primeros pasos

```sh
itm init mi-trabajo
cd mi-trabajo
itm setup                          # tu identidad de git y tu cuenta de GitHub
itm credentials set github-pat     # en tu propia terminal, nunca desde un agente
itm clone mi-repo                  # en repos/, con identidad y hooks
itm doctor                         # el estado de todo, sin red
```

Después abrí tu agente en `mi-trabajo` y traele un issue.

`itm init` crea tu **carpeta de trabajo**: el lugar donde vos y tus agentes
operan tus repos. Tiene tus reglas locales (`AGENTS.md`), el catálogo de tus
repos, lo que sabés de ellos y un registro de pedidos; los repos se clonan
adentro, en `repos/`. Las herramientas y las reglas base vienen del paquete;
la carpeta de trabajo es tuya y queda privada. `itm catalog search` busca en
el catálogo y, después de `itm catalog refresh`, también en un cache de todos
los repos de tu cuenta de GitHub, marcando los que el catálogo no tiene.

El registro es un repositorio git propio (`itm journal init`), con un remoto
privado si querés una copia fuera de la máquina (`itm journal remote --create
<nombre>`, que audita su historia antes del primer push). Cada sesión commitea
solo sus entradas con `itm journal commit`, que las sube en el acto y espera a
otra sesión que esté commiteando: varios agentes escriben el registro a la vez
sin pisarse.

La carpeta de trabajo también puede ser un repositorio git tuyo, y sus cambios
(reglas locales, conocimiento, catálogo) siguen el mismo circuito que un repo
con el nombre reservado `work-folder`: `itm branch work-folder --branch
feature/<slug> --task "..." --worktree` pone la rama en `.itm/wt/<slug>`, así
la carpeta no cambia de rama mientras otras sesiones leen sus reglas, e `itm
commit`, `push`, `ci` y `merge` la reciben como `work-folder@<slug>`. `itm
merge` te deja a vos lo que decide los controles: los permisos de los agentes
(`.claude/`), `.itm/`, `itm.env`, los catálogos que aflojan los controles o el
autopiloto (`profiles.tsv`, `reserved.tsv`, `mutations.tsv`, `autopilot.tsv`,
`autopilot-deny.tsv`, `suppressions.tsv`) y lo que `catalog/reserved.tsv` lista para
`work-folder`. Su CI lo agregás vos: sin uno, `itm merge` solo mergea un cambio
de documentación. `itm update` quita el worktree cuando su rama se mergea.

Las reglas base son lo que sigue tu agente: cómo se trata un pedido (entender,
clasificar, registrar, ejecutar, cerrar), las ramas, qué necesita tu
confirmación antes de actuar hacia afuera, qué controlan los hooks, cómo se
guardan las credenciales y cómo la carpeta de trabajo aprende de sus errores.
`itm init` las copia a `.itm/rules/` y tu `AGENTS.md` apunta ahí; volvé a
correrlo después de actualizar. Tus reglas propias van en `AGENTS.md`.

Una sesión larga compacta la conversación, y con ella las reglas que tu
agente había leído. Por eso en Claude Code las **reglas clave se cargan
solas**: `itm init` agrega dos hooks a `.claude/settings.json`. Cuando una
sesión se abre, se reanuda o se compacta, la versión corta de las reglas base
entra en su contexto; cuando se abre corre además `itm update`, y sin red la
sesión se abre igual y lo avisa. Y una rama creada con git a mano en uno de
tus repos (`git switch -c`, `git checkout -b`, `git branch <nueva>`), en Bash
o en PowerShell, se frena con el comando `itm branch` que corresponde. Una
carpeta de trabajo que ya tenés los recibe con `itm init`; `itm` tiene que
estar en el `PATH` de tu agente. Codex (`itm codex`) recibe solo el freno de
la rama; Grok Build, eso y la actualización, no las reglas clave ([detalle](https://github.com/sosajseba/issue-to-merge/blob/main/docs/autopilot.es.md#grok-build)).

`itm init` también escribe `knowledge/issue-template.md`, la plantilla de un
issue que el piloto automático puede tomar (qué pasa hoy, qué tiene que pasar,
criterios de aceptación para recorrer, fuera de alcance, depende de, zona). Es
tuya: una segunda corrida la deja como la editaste, y el flujo de mejoras
apunta a ella.

`itm init` también escribe los **permisos de una sesión manual** de tu agente
(en Claude Code, `.claude/settings.json`). **Niegan** leer archivos `.env`,
claves privadas, archivos de credenciales (`~/.ssh` incluido) y archivos de
secretos (`*.secret`, `secret-data/`), volcar el entorno (`env`, `printenv`),
imprimir la URL de un remoto, la configuración del credential helper de git,
`gh auth login`, el estado y las salidas crudas de Terraform
(`itm terraform-state` los lee enmascarados) y saltear los hooks de git
(`--no-verify`, `core.hooksPath`); **preguntan** antes de `curl`, `wget`, `gh`,
`git push`, una escritura por `itm api`, `itm review`, `itm comment`,
`itm clone` y una edición de `.claude/` o `.itm/`; y **permiten** los comandos de `itm` que el visto bueno a
un plan ya cubre (`branch`, `commit`, `push`, `ci`, `merge`...) y los que solo
leen. Son una baranda, no un encierro: las reglas de archivos cubren las
herramientas de archivos del agente, no un `cat` por la terminal, y las reglas
base prohíben las dos cosas. Si lo volvés a correr sobre una carpeta que ya los tiene, conserva tus
entradas y tus hooks y solo agrega lo que falta; `itm doctor` avisa cuando falta una de sus
entradas. Un agente sin esos permisos (o `ITM_AGENT=none`) se informa como
desprotegido: sus sesiones manuales dependen solo de los hooks y de vos.

Para tu agente (Claude Code, Grok Build o Codex; `ITM_AGENT` en `itm.env`, o
`none`), `itm init` instala además tres agentes auxiliares en un modelo más chico y con
esfuerzo medio, con herramientas de solo lectura: un **explorador** que busca
dónde está algo y devuelve las rutas y las líneas, un **lector de salidas** que informa cada caso
que falló de una salida guardada de tests, de `itm mutate` o del CI, y un
**revisor** que contrasta un diff o un análisis con el código sin conocer la
conclusión de tu sesión. Y dos skills, **request** y **development**, que
apuntan a los flujos. Lo que devuelven lo verifica la sesión principal antes
de afirmarlo. Un auxiliar que editás se conserva; `itm doctor` lista lo
instalado. Codex recibe los mismos en su forma: las skills en
`.agents/skills/`, y los agentes auxiliares como roles de sus subagentes en la
línea de comando de `itm codex` y del autopiloto.

## Comandos

| | |
| --- | --- |
| **Carpeta de trabajo** | `init`, `setup`, `credentials`, `doctor`, `hooks`, `catalog`, `clone`, `update`, `update-repos` |
| **El circuito** | `branch`, `commit`, `push`, `sync-main`, `ci`, `merge` |
| **GitHub** | `issue`, `comment`, `review`, `read`, `api` |
| **Controles** | `audit`, `mutate`, `test`, `verify`, `measure` |
| **Autopiloto y sesiones** | `autopilot`, `sessions`, `report` |
| **Entorno local** | `instance`, `seed`, `local` |
| **Leer sin riesgo** | `show-config`, `terraform-state`, `pdf`, `usage` |

`itm --help` los lista e `itm <comando> --help` explica cada uno.

## Hoja de ruta

La primera versión está completa: los hooks, el circuito entero, los comandos
de GitHub, los controles y las sesiones en paralelo con sus instancias,
publicada en PyPI, y ahora el autopiloto. Lo próximo: más agentes para el
autopiloto (hoy Claude Code).

## Hecho con agentes

Este proyecto se desarrolla con agentes de código, bajo las mismas reglas que
trae: cada cambio después del primer commit llegó por un issue, una rama de trabajo, un pull request con
el CI en verde y un merge con controles. Las contribuciones hechas con agentes
son bienvenidas: ver [CONTRIBUTING](https://github.com/sosajseba/issue-to-merge/blob/main/CONTRIBUTING.md) (en inglés).

## Licencia

[MIT](https://github.com/sosajseba/issue-to-merge/blob/main/LICENSE) © Juan Sosa
