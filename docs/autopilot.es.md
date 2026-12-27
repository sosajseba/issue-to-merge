# El autopiloto

[Read in English](autopilot.md)

`itm autopilot` toma los issues que aprobás y corre una sesión de un agente
por issue, hasta un pull request con el CI en verde o hasta el merge, detrás
de los mismos controles que una sesión manual. Es un script, no un agente: no
interpreta el issue. En cada pasada (una ronda) mira las sesiones que lanzó,
cierra las que terminaron, retoma una vez la que murió y lanza nuevas hasta los
topes. Lo que sigue una sesión es
[el flujo del autopiloto](https://github.com/sosajseba/issue-to-merge/blob/main/src/issue_to_merge/rules/flows/autopilot.md)
de las reglas base.

No corre nada hasta que lo configurás y lo prendés. Nunca mergea nada en un
repo que no pusiste en `catalog/autopilot.tsv`.

## Configurarlo

1. Elegí los repos y quién aprueba, en `catalog/autopilot.tsv` de la carpeta de
   trabajo, una fila por repo, con los campos separados por TAB:

   ```
   mi-repo	tu-usuario	pr	1
   ```

   | Campo | Qué es |
   | --- | --- |
   | repo | El nombre (de `ITM_GITHUB_OWNER`) o `cuenta/repo` |
   | approvers | Usuarios de GitHub separados por comas: el autopiloto toma solo los issues que abren ellos ([aprobación](#aprobación)) |
   | mode | `pr` (el de siempre si va vacío) o `merge` ([modos](#modos)) |
   | sessions | Sesiones a la vez para ese repo (1 si va vacío) |

   Después, opciones como `nombre=valor`, cada una en su campo:

   | Opción | Qué hace |
   | --- | --- |
   | `depends-on=<título>\|...`, `zone=<título>\|...`, `criteria=<título>\|...` | Otros títulos que se leen como `## Depends on`, `## Zone` y `## Acceptance criteria` (para issues escritos en otro idioma) |
   | `nothing=<palabra>\|...` | Otras palabras que se leen como `Nothing` (o `None`) en `## Depends on` y `## Zone`: la palabra para "sin dependencias" o "sin zona" en el idioma de los issues, como `nothing=Nada\|Ninguno`. La palabra cuenta entera: `Nada` y `Nada.` son nada, `Nadador` no |
   | `label-<rol>=<nombre>` | El nombre de una etiqueta del repo. Los roles son `manual`, `on-hold`, `in-progress`, `needs-person` y `revert` |
   | `priority=<etiqueta>\|...` | Las etiquetas de prioridad del repo, de la más a la menos urgente, como `priority=blocker\|priority: high\|priority: low`: el orden en que se toman sus issues ([orden](#el-orden-de-los-issues)). Sin ella, por número |

   Las líneas que empiezan con `#` son comentarios. Una fila mal formada frena
   el autopiloto: no se toma nada de un catálogo que no se puede leer entero.

2. Los valores globales van en `itm.env` (o `.itm/config.env`):

   | Variable | Por defecto | Qué es |
   | --- | --- | --- |
   | `ITM_AUTOPILOT_SESSIONS` | 2 | Sesiones a la vez, en total |
   | `ITM_AUTOPILOT_HOURS` | 2 | Horas que puede correr una sesión antes de cortarla |
   | `ITM_AUTOPILOT_WARN` | 20 | Minutos antes del corte en los que se le avisa a la sesión, una vez ([su tiempo](#frenarlo-y-mirarlo)) |
   | `ITM_AUTOPILOT_QUIET` | 20 | Minutos que puede quedar quieta una sesión cuyo turno terminó sin `finish` |
   | `ITM_AUTOPILOT_STALE` | 24 | Horas sin actividad tras las que una pasada avisa de un issue en curso en otro lado |
   | `ITM_AUTOPILOT_LAUNCHER` | `tmux` si está instalado | `tmux`, `headless` o `command` ([lanzadores](#lanzadores)) |
   | `ITM_AUTOPILOT_AGENT` | `claude` | El agente ([adaptadores](#adaptadores)) |

   El modelo y el esfuerzo de cada sesión salen de los niveles de las reglas
   base; un `catalog/models.tsv` opcional los cambia: qué modelo es cada
   nivel, y qué nivel y esfuerzo le tocan a cada tipo de pedido, un tipo nuevo
   incluido
   ([modelos](https://github.com/sosajseba/issue-to-merge/blob/main/src/issue_to_merge/rules/flows/models.md)).
   Una fila mal formada frena la pasada, con el número de línea, e
   `itm doctor` la muestra.

3. `itm autopilot setup <repo>` muestra las etiquetas que le faltan al repo y,
   con tu confirmación, las crea (`--yes` se saltea la pregunta: solo después de
   que confirmaste). `itm autopilot status <repo>` y `task <n> --repo <repo>`
   se limitan a un repo. Hasta que existan no se lanza nada ahí.
4. `itm autopilot status` muestra qué se tomaría, qué espera y por qué (una
   dependencia sin terminar, una zona que se pisa con la de otra sesión, una
   aprobación que una edición tiró), sin cambiar nada. `itm autopilot pass
   --dry-run` dice qué haría una pasada.
5. Corré las pasadas: `itm autopilot loop` en una terminal, o el programador
   del sistema ([programadores](#programadores)).

## Aprobación

Un issue se toma solo si está abierto, lo abrió uno de los aprobadores del
repo y ninguna etiqueta lo deja afuera (`manual`, `on-hold`, `in-progress`,
`needs-person`). El autor lo verifica el script en GitHub, nunca por el texto
del issue.

La lista `approvers` es como decidís de quién se toman los issues: no hay
comodín para cualquiera, y ninguna etiqueta aprueba un issue. Un issue que
abrió alguien fuera de la lista no se toma nunca; si interesa, un aprobador
abre uno propio (puede enlazar el original).

Si alguien que no aprueba editó el cuerpo después de abrirlo, la aprobación se
cae y el issue espera.

Una sesión no ve lo que escribe cualquiera: `itm autopilot task <n>` le da el
cuerpo y solo los comentarios de los aprobadores (y no los que un ajeno editó
después). Lo que lee es la tarea, nunca un permiso.

Las imágenes también cuentan: pegá una captura, mejor con marcas, en el cuerpo
o en un comentario de un aprobador, y la sesión la recibe como un archivo local
para abrir. Decí cómo leerla («lo que no está marcado queda como está»). Solo
se bajan adjuntos alojados en GitHub, en PNG, JPEG, GIF o WebP, de hasta 10 MB
cada uno y 20 imágenes o 50 MB por issue; el texto dice cuál quedó afuera y por
qué. Quedan en `.itm/images/`, que git ignora, hasta que la sesión se mergea,
se limpia su worktree o, pasados 30 días, se baja otra imagen. En una sesión manual, `itm read <repo> --issue <n>` da
lo mismo.

Un issue espera a los que nombra bajo `## Depends on` (números como `#12, #13`)
hasta que estén hechos, y a un issue que ya está en curso sobre la misma
`## Zone` (rutas entre comillas invertidas), lo corra quien lo corra. Las dos fallan cerradas: un número que no
puede resolver, o una sección con texto y sin ningún `#N`, deja el issue
esperando, con el motivo. `revert` en un pull request mergeado, puesta por un
aprobador, lanza una sesión que lo revierte; su pull request lleva una sección
`## Retro`: por qué pasó el cambio revertido y el control que lo hubiera
frenado, con su nivel (código, chequeo, verificación, prosa o revisión).

Tampoco se toma un issue con toda su `## Zone` en rutas que mergea una persona
(las que `itm merge` rechaza: `.github/`, infraestructura, permisos, secretos,
las filas de `catalog/reserved.tsv` y las del `.itm/catalog/reserved.tsv` del
repo, salvo las marcadas `kind`): una sesión solo frenaría al llegar. La
pasada dice el motivo en un comentario del issue, una sola vez, e
`itm autopilot status` lo lista entre los que esperan. Un aprobador le pone
`manual`, o da el visto bueno con un comentario cuyo primer renglón es
`/itm go-ahead`: entonces una sesión llega hasta el pull request, y lo mergea
una persona. Con una sola ruta que no sea reservada, el issue se toma como
cualquier otro. `itm issue` avisa cuando crea uno así sin `manual`. Desde
una sesión, `itm comment` e `itm api` se niegan a escribir el visto bueno y a
editar el texto de un issue. Se guían por la marca de la sesión: es un control
para una sesión que sigue sus reglas, no una barrera para una que se la saca.

`itm issue`, en un repo del autopiloto, frena un issue que tomaría y no tiene
`## Acceptance criteria` (o un título del `criteria=` de su fila) con al menos
un renglón (o lleva `manual`), y desde
una sesión del autopiloto un issue siempre lleva `manual`: el autopiloto no se
alimenta solo.

### El orden de los issues

Primero van los reverts y después los issues por número. Con `priority=` en la
fila del repo, los issues van por la posición de su etiqueta en esa lista, y
por número dentro de la misma etiqueta:

- Un issue con varias de las etiquetas cuenta como la más urgente; uno sin
  ninguna va después de todas las de la lista.
- Cuando las zonas de dos issues se cruzan, se toma el más urgente y el otro
  lo espera, sean cuales sean sus números.
- Un issue urgente que espera solo por una zona conserva su lugar: uno menos
  urgente cuya zona se cruza con la suya también espera, con el motivo, y uno
  que no se cruza puede arrancar. Un issue frenado por otra cosa (una
  dependencia, una zona reservada, sin aprobación) no frena a nadie.

La etiqueta solo ordena los issues que pasaron todos los demás controles: no
aprueba nada, no saltea nada y nunca frena una sesión que corre.
`itm autopilot status` la muestra al lado del título. Una etiqueta de la lista
que el repo no tiene cuenta como cualquier otra que falta: no se lanza nada
ahí hasta que `itm autopilot setup <repo>` la crea. Una etiqueta vacía o
repetida, o que ya es la de un rol, es una fila mal formada.

### Varias carpetas de trabajo sobre un repo

Dos personas pueden correr el autopiloto sobre el mismo repo, cada una desde
su carpeta de trabajo. Antes de poner `in-progress`, una pasada comenta un
marcador con el id de su carpeta (al azar, guardado en
`.itm/autopilot/folder-id`). Un `in-progress` sin sesión pasa a
`needs-person` solo si es de esta carpeta: su último marcador lleva el id de
esta carpeta, lo escribió su cuenta y la etiqueta no se sacó después.
Cualquier otro (de otra carpeta, o de una persona que trabaja el issue a mano)
se respeta: no se toma, su `## Zone` cuenta como ocupada y, tras
`ITM_AUTOPILOT_STALE` horas sin actividad en el issue, la pasada solo lo
avisa. `itm autopilot status` los lista, con su dueño.

## Modos

- **`pr`** (el de siempre): la sesión llega hasta un pull request con el CI en
  verde y frena, con el link, como `needs-person`. `itm merge` se niega en su
  sesión. Es el modo para empezar y el de un repo que no es tuyo.
- **`merge`**: llega hasta `itm merge`, con todos sus controles. Un pull request
  que toca `.github/`, la infraestructura, permisos, secretos o una ruta de
  `catalog/reserved.tsv` lo sigue mergeando una persona: frena con su link.

Sea cual sea el modo, el script verifica el final en GitHub: un merge vale solo
si el pull request está mergeado y el issue cerrado.

## Lanzadores

Un lanzador abre una sesión, dice si está viva y la cierra; solo el lanzador
por comandos puede además leer su pantalla; tmux, y el lanzador por comandos con
su plantilla de escribir, pueden escribirle una línea a la sesión (el aviso
antes del tope de horas). Todos arrancan `itm autopilot _run <repo>@<n>` (un envoltorio
interno, que no se corre a mano) que pone la marca de sesión
`ITM_AUTOPILOT_SESSION=<repo>@<n>` y arranca el agente con una lista de
argumentos, sin shell.

La marca también firma lo que hace la sesión: `itm commit` le agrega a cada
commit el trailer `Autopilot-Session: <repo>@<n>` (el autor sigue siendo la
persona de `.itm/config.env`) e `itm push --pr` pone al pie del cuerpo del
pull request quién lo abrió y el mismo trailer. `git log
--format='%(trailers:key=Autopilot-Session,valueonly)'` los lista. Fuera de
una sesión, no se agrega nada.

| Lanzador | Sistemas | La ves y le escribís con |
| --- | --- | --- |
| `tmux` (el de siempre donde está instalado) | Linux, macOS | `tmux attach -t itm-autopilot`, una ventana por sesión |
| `headless` | Linux, macOS, Windows | `itm autopilot logs <repo>@<n> [--follow]`; no se le puede escribir |
| `command` | Linux, macOS, Windows | La aplicación de terminal en la que trabajás (un IDE con pestañas de terminal, otro multiplexor), por su línea de comandos |

Una sesión que nadie ve es una decisión de la persona: `headless` se usa solo
con `ITM_AUTOPILOT_LAUNCHER=headless`. Sin tmux y sin esa variable no se lanza
nada.

### El lanzador por comandos

`ITM_AUTOPILOT_LAUNCHER=command` maneja cualquier aplicación de terminal que
tenga línea de comandos. Lo definís en `itm.env` (o `.itm/config.env`) con
plantillas: cada una es una lista JSON de argumentos, que corre como lista,
nunca por un shell, desde la carpeta de trabajo, con hasta 60 segundos para
contestar.

| Variable | Obligatoria | Qué hace | Su código de salida |
| --- | --- | --- | --- |
| `ITM_AUTOPILOT_COMMAND_OPEN` | sí | Abre una ventana que corre la sesión | 0: abrió; otro: el lanzamiento falla |
| `ITM_AUTOPILOT_COMMAND_ALIVE` | sí | Dice si la ventana sigue ahí | 0: sigue; otro: no |
| `ITM_AUTOPILOT_COMMAND_ALIVE_KEY` | no | Para una aplicación cuya plantilla de mirar sale con 0 también para una ventana ya cerrada y dice dentro de su respuesta JSON si sigue: dónde, con claves separadas por puntos (`result.terminal.connected`); la ventana sigue solo si el valor ahí es `true`. Una respuesta que no es JSON, o sin esa clave, es una ventana que no está | |
| `ITM_AUTOPILOT_COMMAND_CLOSE` | sí | Cierra la ventana | 0: cerró; otro: un aviso (la de una ventana que quedó para la persona se reintenta en la pasada siguiente) |
| `ITM_AUTOPILOT_COMMAND_READ` | no | Escribe en su salida el texto de la pantalla de la ventana | 0: la leyó; otro: no |
| `ITM_AUTOPILOT_COMMAND_SEND` | no | Escribe una línea en la ventana, como si se tipeara, y Enter: el aviso antes del tope de horas | 0: la escribió; otro: la próxima pasada lo intenta de nuevo |
| `ITM_AUTOPILOT_COMMAND_HANDLE` | no | Dónde está el handle en el JSON que contesta la plantilla de abrir: claves separadas por puntos (`result.terminal.handle`) | |
| `ITM_AUTOPILOT_COMMAND_READY` | no | Dice si la aplicación puede abrir ventanas ahora (está abierta), con hasta 20 segundos para contestar | 0: lista; otro, o sin respuesta a tiempo: no está lista |
| `ITM_AUTOPILOT_COMMAND_READY_KEY` | no | Para una aplicación que sale con 0 y dice dentro de su respuesta JSON si está lista: dónde, con claves separadas por puntos (`result.runtime.reachable`); el valor ahí tiene que ser `true` | |

Los marcadores, dentro de cualquier argumento:

| Marcador | En | Qué pasa a ser |
| --- | --- | --- |
| `{title}` | todas menos lista | La sesión, `<repo>@<n>` |
| `{folder}` | todas | La carpeta de trabajo |
| `{command}` | abrir | El envoltorio en una línea: con las comillas del shell POSIX, o en Windows con las de los argumentos de un programa (`subprocess.list2cmdline`), que no protegen `& \| ^ %` de `cmd.exe`: ahí, mejor `{argv}` |
| `{argv}` | abrir | El envoltorio en argumentos separados; tiene que ser un argumento entero |
| `{text}` | escribir | La línea a escribir, un argumento |
| `{handle}` | mirar, cerrar, leer, escribir | Lo que contestó la plantilla de abrir (sin espacios a los lados: una línea, no vacía, que no empieza con `-`), o el valor en `ITM_AUTOPILOT_COMMAND_HANDLE` |

El programa (el primer argumento) es un nombre o una ruta, sin marcadores. Un
marcador que la plantilla no toma, una plantilla que no es una lista de
textos o una obligatoria que falta frenan el lanzamiento con el motivo: no se
lanza nada a ojo.

Cómo va una sesión:

1. La plantilla de abrir abre la ventana con `{command}` (o `{argv}`), y su
   respuesta da el handle.
2. El envoltorio escribe su propio pid en la carpeta de la sesión y espera;
   el lanzamiento escribe la sesión y el envoltorio arranca el agente. Un
   envoltorio que no arranca en 2 minutos, una plantilla de abrir que sale con
   error o una respuesta sin el handle dejan la sesión sin lanzar, con el
   motivo (el issue queda `needs-person`), y el envoltorio nunca arranca el
   agente. Cada lanzamiento tiene su ficha: un envoltorio de un lanzamiento
   anterior que una terminal lenta arranca tarde nunca arranca su agente.
3. La sesión está viva mientras lo esté el proceso del envoltorio (su pid y su
   hora de arranque, como en los otros lanzadores). Se corta igual: primero
   Ctrl+C, después el árbol de procesos. Si la terminal no arranca el
   envoltorio al frente de su propio grupo de procesos, el Ctrl+C pasa a ser
   un SIGTERM al agente, y el corte alcanza solo al envoltorio y al agente. En
   Windows el Ctrl+C (CTRL_BREAK) solo llega a una sesión de la consola de
   quien la corta: una sesión en otra terminal se corta con su árbol de una.
4. Cuando termina, la plantilla de cerrar cierra su ventana, si la de mirar
   dice que sigue ahí.

Con la plantilla de leer, `itm autopilot status` muestra las sesiones que
corren y lo que dice su pantalla: `waits for a permission` (espera un
permiso), `working` (trabajando) o `its turn ended: it waits for the person`
(terminó su turno: espera a la persona).

La plantilla de lista es para una aplicación que no está siempre abierta. Cada
pasada la corre una vez, primero; mientras falla, la pasada es como una pausa:
no lanza ni retoma nada, las sesiones que corren se siguen mirando, ningún
issue queda `needs-person`, y una sesión que murió (cerrar la aplicación suele
terminarlas todas) guarda su única retoma para la primera pasada que encuentra
la aplicación lista otra vez, dentro de `ITM_AUTOPILOT_HOURS`. La pasada,
`itm autopilot status` y la línea del autopiloto de `itm doctor` dicen por qué
y desde cuándo. Sin la plantilla, una aplicación cerrada hace fallar cada
lanzamiento, y su issue queda `needs-person`. El único marcador que toma es
`{folder}`.

Un ejemplo, para Orca (`orca-ide`): su `terminal show` sale con 0 también para
una pestaña que ya se cerró, con `"connected": false` en la respuesta, así que
la plantilla de mirar va con su clave; su `status` dice adentro si la
aplicación está corriendo. Para otra aplicación, la misma forma con sus
comandos:

```sh
ITM_AUTOPILOT_LAUNCHER=command
ITM_AUTOPILOT_COMMAND_OPEN=["orca-ide", "terminal", "create", "--worktree", "path:{folder}", "--title", "itm {title}", "--command", "{command}", "--json"]
ITM_AUTOPILOT_COMMAND_HANDLE=result.terminal.handle
ITM_AUTOPILOT_COMMAND_ALIVE=["orca-ide", "terminal", "show", "--terminal", "{handle}", "--json"]
ITM_AUTOPILOT_COMMAND_ALIVE_KEY=result.terminal.connected
ITM_AUTOPILOT_COMMAND_CLOSE=["orca-ide", "terminal", "close", "--terminal", "{handle}", "--tab", "--json"]
ITM_AUTOPILOT_COMMAND_READ=["orca-ide", "terminal", "read", "--terminal", "{handle}", "--screen"]
ITM_AUTOPILOT_COMMAND_SEND=["orca-ide", "terminal", "send", "--terminal", "{handle}", "--text", "{text}", "--enter", "--json"]
ITM_AUTOPILOT_COMMAND_READY=["orca-ide", "status", "--json"]
ITM_AUTOPILOT_COMMAND_READY_KEY=result.runtime.reachable
```

### Las sesiones abiertas a mano: `itm sessions watch`

Las mismas plantillas siguen las sesiones que vos, o una sesión principal,
abren a mano en esa aplicación (varias en paralelo, una por issue), que el
autopiloto no vigila:

```sh
itm sessions watch fix-login=<handle> docs-api=<handle>
```

`<handle>` es lo que contestó la plantilla de apertura para esa ventana, y el
título es un nombre tuyo para la línea que imprime. Cada 15 segundos
(`--interval`) le pregunta a cada ventana si sigue (la plantilla alive), lee
su pantalla (la plantilla read, obligatoria: sin ella el comando frena y lo
dice) y la clasifica con los patrones de pantalla del agente de la carpeta de
trabajo (`ITM_AGENT`, o `--agent`: Claude Code, en `agents.py`, Codex, en
`codex.py`, o Grok Build, en `grok.py`; otro agente suma los suyos):

| Estado | Cuándo |
| --- | --- |
| `asks for a permission` | El agente espera que la persona apruebe algo |
| `waits for the person` | La sesión escribió `FOR THE PERSON: <qué hacer>` al empezar un renglón, y después no vino ni un renglón del prompt con texto ni un mensaje nuevo de la sesión |
| `working` | Corre un paso: el spinner con su contador |
| `waiting on something of its own` | Sin correr un paso, pero con comandos, monitores o subagentes suyos en segundo plano |
| `idle` | Nada de lo anterior, en dos lecturas seguidas |
| `no terminal` | La plantilla alive dice que la ventana no está (sin esa plantilla, falló la lectura) |
| `read error` | La lectura se colgó o falló |
| `finished` | La sesión registró su fin con `itm sessions finish` y está quieta (abajo) |

Imprime `HH:MM:SS <título>: <estado>` solo cuando un estado cambia, y nunca lo
que dice la pantalla: la pantalla es contenido externo. Termina solo cuando
terminaron todas las sesiones (`--rounds N` corta después de N lecturas): se
deja corriendo en segundo plano, en Claude Code con la herramienta Monitor,
desde que se abre la primera sesión hasta que termina la última, y en cada
cambio de estado de una sesión se lee su pantalla.

Una sesión que terminó su pedido (su pull request mergeado o cerrado, su
entrada del registro guardada) lo dice como último paso, con el título con el
que se la vigila (se lo dice quien la lanza):

```sh
itm sessions finish fix-login --pull-request app#42 --journal journal/requests/2026-12-12-fix-login.md
```

Verifica, cerrando ante la duda, que el pull request esté mergeado o cerrado
en GitHub y que la entrada del registro esté commiteada y, si el registro
tiene remoto, subida, y deja el fin en `.itm/sessions/finished/<título>.json`.
Cuando el watch ve esa sesión quieta con su fin registrado, vuelve a mirar el
pull request en GitHub, cierra su pestaña con la plantilla close
(`ITM_AUTOPILOT_COMMAND_CLOSE`; sin ella, o si falla, dice que se cierre a
mano), imprime `<título>: finished` y una línea con lo que queda:
`still watched: <título> (<estado>), ...`, o `none left: every session
finished`, y ahí termina. Si la verificación falla, la sesión sigue `idle` y
`<título>: finish not verified: <por qué>` lo dice una vez por motivo. Nunca
le da otro pedido a la sesión: seguir es cosa de quien la lanzó. Una sesión
del autopiloto termina, en cambio, con `itm autopilot finish`. Una carpeta de trabajo cuyas sesiones escriben esa línea
en otro idioma la configura con `ITM_PERSON_MARK` (por ejemplo
`ITM_PERSON_MARK=PARA LA PERSONA:`); `FOR THE PERSON:` se reconoce igual.

## Programadores

- `itm autopilot loop [--every 10m]`: una pasada ahora y después una cada pocos
  minutos, en primer plano, en todos los sistemas. Ctrl+C frena las pasadas, no
  las sesiones.
- `itm autopilot install [--every 10m] [--enable]`: escribe el programador del
  sistema para esta carpeta de trabajo y dice cómo prenderlo; `--enable` lo
  prende, y eso lo decidís vos.

  | Sistema | Programador |
  | --- | --- |
  | Linux | Un temporizador y un servicio de systemd del usuario en `~/.config/systemd/user/`, con `KillMode=process` |
  | macOS | Un LaunchAgent en `~/Library/LaunchAgents/`, con `AbandonProcessGroup` |
  | Windows | Una tarea del Programador de tareas, mientras tenés la sesión abierta |

  En todos las sesiones sobreviven a la pasada que las lanzó. El comando imprime
  cómo apagar el programador.

Dos pasadas nunca se superponen: una toma el candado del autopiloto o termina.

## Frenarlo y mirarlo

- `itm autopilot pause [--reason <texto>]`: no lanza nada nuevo; lo que corre
  se sigue vigilando. `itm autopilot resume` sigue.
- `itm autopilot stop [--reason <texto>]`: pausa y corta las sesiones que
  corren, con Ctrl+C primero para que `itm mutate` restaure su archivo. La pasada
  siguiente deja las cortadas como `needs-person`.
- Se pausa solo cuando dos sesiones seguidas mueren en menos de dos minutos
  (algo está roto: el agente, su login), y no lanza con la carpeta de trabajo fuera de su rama por defecto, sucia o
  con commits sin pushear, con el presupuesto del agente agotado, o con la
  plantilla de lista del lanzador por comandos fallando (y entonces tampoco
  retoma). Una sesión que pasa `ITM_AUTOPILOT_HOURS` se corta y su issue queda
  `needs-person`.
- Una sesión la siguen, la costean y la retoman con el agente con que se
  lanzó (el de su registro), aunque `ITM_AUTOPILOT_AGENT` haya cambiado
  mientras: si ese agente no se puede usar, o no puede distinguir cuál es la
  sesión que lanzó (una bifurcación de Codex), la retoma espera y no se
  gasta. Su consumo se cuenta una vez: la fila de la retoma tiene lo que
  consumió hasta ahí, y la del cierre solo lo que vino después, en tokens y
  en USD (un monto en USD menor que el ya contado volvió a empezar con el
  proceso retomado, y se toma tal cual).
- Una sesión sabe cuánto tiempo tiene, para dosificar el trabajo y terminar
  con un traspaso limpio en lugar de cortarse a mitad de camino: su prompt
  (y el que la retoma) dice cuándo empezó y cuándo se corta, cada comando
  `itm` que corre dice en stderr cuánto le queda (`autopilot session demo@7:
  35 min left of 2 hours (cut at 15:30)`), y cuando le quedan
  `ITM_AUTOPILOT_WARN` minutos o menos (la mitad de las horas, si es menos) la pasada le
  escribe un aviso, una vez: con tmux, o con la plantilla de escribir del lanzador por comandos.
  A una sesión sin pantalla no se le puede escribir, y ve solo la línea de
  sus comandos. El corte sigue como freno final.
- Una sesión que termina como `needs-person` con su proceso vivo (corrió
  `finish --needs-person`, el merge que dijo no es tal, o terminó su turno y
  quedó quieta) no se corta, con los lanzadores tmux y por comandos: su
  agente espera al final de su turno y su ventana queda abierta, para que
  leas qué intentó y le escribas. No cuenta para `ITM_AUTOPILOT_SESSIONS` ni
  para `ITM_AUTOPILOT_HOURS`, y no se le aplica el control de quieta: en su
  lugar se lanza otro issue. Cada pasada la vuelve a mirar, y cuando el issue
  se cierra o pierde `needs-person` la corta (Ctrl+C primero) y cierra su
  ventana; si cerrarla falla (la terminal no contesta), la pasada siguiente
  lo reintenta. Si cerrás su ventana vos, se olvida. `itm autopilot stop` no
  las corta; la que corta el tope de horas o `stop` se cierra como siempre.
  `itm autopilot status` las lista aparte de las que corren.
- `itm autopilot status` (qué se tomaría), `itm autopilot summary [--days N]
  [--quality]` (qué hizo, qué lo frenó, el costo, si lo mergeado acertó y
  lo que las sesiones reportaron sin frenar) y la
  línea del autopiloto de `itm doctor`, que lee la última pasada sin red.

### Qué lo frenó, y qué podía evitar el issue

Una sesión que frena dice la causa, de una lista fija: `itm autopilot finish
<n> --needs-person "<motivo>" --cause <causa>`. `reserved` (infraestructura o
una ruta reservada), `too-big` (demasiado grande) y `decision` (una que el
issue deja abierta) son lo que el issue podía decir; `ci`, `tool` (una
herramienta o política de itm), `merge` (solo falta el merge) y `other`, no.
Cuándo va cada una está en las reglas de la sesión
(`.itm/rules/flows/autopilot.md`, "When to stop").

`itm autopilot summary`, con o sin `--quality`, muestra los frenos del período
por causa y la proporción de sus sesiones con uno que el issue podía evitar,
al lado de la misma cantidad de días anteriores:

```
Stops for the person: 3, in 3 of 12 sessions, by cause:
  2x reserved (avoidable from the issue)
  1x unknown
  Avoidable from the issue: 2 of 12 sessions (17%), against 1 of 9 sessions (11%) in the 7 days before; unknown causes are not counted as avoidable: 1 now, 0 before.
```

- Una sesión que frenó, recibió la respuesta en su ventana y siguió hasta el
  merge cuenta como mergeada y también como freno.
- Una sesión que solo preguntó en su terminal (su turno terminó con la línea
  para la persona, `FOR THE PERSON:` o `ITM_PERSON_MARK`) cuenta como un freno
  con la causa `unknown`, por larga que sea la charla. Se lee de su transcript al cerrarla, con Claude Code y
  Codex; el de Grok no tiene horas, así que ahí cuentan solo los frenos
  registrados con `finish`.
- `session` es el freno que decidió la pasada: la sesión se cortó, murió,
  quedó quieta sin preguntar o dijo un merge que no es tal.
- Una fila del historial anterior a las causas sale como `unknown`: la causa
  nunca se adivina del texto del motivo.

### Si los merges acertaron

Para decidir con datos qué puede mergear solo `itm merge`, `itm autopilot
summary` termina con la calidad de lo que mergeó solo el autopiloto, de todo
lo que mergeó `itm merge` y, aparte, de lo que mergeó la persona en GitHub,
para comparar:

- `itm merge` anota cada merge en `.itm/merges.jsonl`: las vueltas de CI (los
  heads distintos de la rama que corrieron el CI del pull request), las horas
  desde que se abrió el pull request hasta el merge, la versión con que corrió,
  la sesión del autopiloto, si la hay, y quién lo mergeó (`by`: `itm`).
- Un pull request propio que la persona mergeó en GitHub también entra, con
  `by: person`: `itm ci <repo> <n> --wait-merge` lo anota cuando ve el merge,
  e `itm autopilot summary --quality` primero completa los pull requests
  propios mergeados en el período que no tienen fila (en los repos del
  registro, de `catalog/repos.tsv`, de `catalog/autopilot.tsv` y el de la
  carpeta de trabajo). Una fila sin `by` es de antes: la escribió `itm merge`.
- Cada sesión guarda la versión con que corrió y, mergeada, las horas desde el
  issue hasta el merge, en su fila del historial.
- La versión es la del paquete y, si la carpeta de trabajo es un repositorio
  git, su commit (`0.3.0+1a2b3c4d5e6f`): con más de una en el período, la
  calidad sale también por versión, para comparar antes y después de un
  cambio de reglas.
- Los pull requests revertidos salen del historial, sin red (una sesión de
  reversión). Con `--quality`, el resumen lee además GitHub, solo GET y una
  vez por pull request: la etiqueta revert o un pull request mergeado con
  título "Revert" que lo nombra lo marcan revertido, y un issue con la
  etiqueta `bug`, abierto después del merge, que lo nombra cuenta como un bug
  que causó. Lo que dijo GitHub queda en `.itm/quality/aftermath.jsonl`, para
  que los objetivos de abajo lo usen sin volver a leer GitHub.

### Los objetivos: velocidad contra calidad

Después de la calidad, el resumen junta un objetivo de velocidad con uno de
calidad, en los últimos 30 días contra los 30 anteriores (si el registro es
más corto, dice cuántos días cubre la ventana anterior), y nombra el cuadrante
del dos por dos en que caen, con una sugerencia. No decide nada.

- **Velocidad:** la parte de los pull requests propios mergeados que se
  mergearon sin la persona (`by: itm`: sesiones del autopiloto y manuales), en
  total y por repo, y la mediana de horas desde que se abrió el pull request
  hasta el merge. Un pull request de reversión del autopiloto queda afuera:
  corrige otro merge. Los merges de la persona llegan al registro solo por
  `itm ci --wait-merge` y por la puesta al día de `--quality`, hacia atrás
  `--days`: cada puesta al día que leyó todos los repos queda en
  `.itm/quality/caught-up.jsonl`, y las ventanas se comparan solo cuando
  puestas al día seguidas cubren las dos hasta el último día (si no, dice
  desde cuándo están cubiertas; `itm autopilot summary --quality --days 60`
  las cubre una vez).
- **Calidad:** la parte revertida o con un bug después, sobre los juzgados:
  una sesión de reversión, o lo que `--quality` leyó en GitHub (en esta
  corrida o guardado de una anterior, con cuándo miró). Un bug tarda en
  aparecer: una mirada limpia cuenta solo si se hizo 7 días o más después del
  merge. `--quality` sigue leyendo solo los pull requests de sus `--days`, así
  que un merge que nunca se miró, o que se miró muy pronto, cuenta como no
  juzgado hasta que una corrida cuyos `--days` lo cubren lo mira de nuevo
  (`--days 60`: las dos ventanas).
- **La espera de la persona:** de lo que mergeó la persona, la mediana de
  horas desde que estuvo listo hasta el merge. Listo es la más tardía de dos
  entregas antes del merge: el primer `itm merge` del último head que llegó al
  clasificador (todos los demás controles pasaron, CI en verde, en
  `.itm/classify/decisions.jsonl`), y la última sesión del autopiloto que
  terminó `needs-person` con ese pull request. La línea dice cuántos tenían
  una.
- **El dos por dos**, con los merges de la persona puestos al día en las dos
  ventanas y al menos 10 mergeados y 10 juzgados en cada una (si no, dice que
  hay pocos datos, y por qué). Más lento: la parte sin la persona bajó más de
  5 puntos, o la mediana hasta el merge creció más de 25% y en media hora o
  más; si la parte y la mediana no coinciden, gana más lento. Peor: la parte revertida o con un bug después subió más de 5 puntos.
  Más rápido (o igual) y no peor: seguir. Más rápido y peor: sumar tests o
  controles para lo que se escapó, la retro de cada uno
  (`.itm/rules/flows/improvements.md`). Más lento y no peor: buscar el nuevo
  cuello de botella; la línea da las vueltas de CI, los `itm sync-main` de las
  sesiones del autopiloto y la espera de la persona de cada ventana. Más lento
  y peor: ajustar (más va a la persona) hasta que se recupere.
- **El clasificador en sombra:** de los pull requests de los últimos 30 días
  que tienen una decisión en sombra (la que `itm merge` anotó en su fila del
  registro o, para lo que mergeó la persona, la última decisión guardada antes
  del merge, de instrucciones y modelo que `catalog/classify.tsv` no aprueba),
  la cuenta de cada decisión por quién mergeó y qué pasó después (revertido,
  con un bug después, limpio, sin mirar), y la fecha y el resultado del último
  `itm classify evaluate`, o que no hay.

Lee el registro de merges, el historial del autopiloto, las decisiones, las
evaluaciones y las aprobaciones del clasificador y sus dos archivos de
`.itm/quality/`: ninguna llamada de red propia.

### Lo que las sesiones reportaron sin frenar

Una sesión tiene dos salidas: mergeado, o `needs-person`. Lo que no estuvo
bien pero no la frenó (un archivo que tendría que estar y no está, una
credencial que contestó raro, una herramienta que falló sin error, un test que
hubo que correr dos veces) se reporta en una línea, y la sesión sigue:

```
itm autopilot report 7 "the instance of the worktree had no seed: ran itm seed again"
itm report "itm ci --wait returned no runs twice before the first one" --repo app@42
```

El primero es para una sesión del autopiloto (su prompt dice que el comando
existe y cuándo usarlo), el segundo para una manual: `--repo <repo>@<n>` dice
de qué repo e issue se trataba, si de alguno. En una sesión del autopiloto el
repo y el issue son los de la sesión, y otro se rechaza. No termina la sesión
ni toca el issue ni sus etiquetas. La línea pasa por la política de contenido
(sin credenciales, sin la ruta de la carpeta de trabajo, sin frases que la
delaten: una que no pasa se rechaza y no se registra nada) y va a
`.itm/reports.jsonl` con el repo, el issue, la hora, la versión y si la sesión
era del autopiloto o manual. Sin red.

`itm autopilot summary` lista los reportes del período, agrupados cuando lo
mismo se repite en varias sesiones (no cuentan mayúsculas, espacios ni
números), lo más repetido primero, con las sesiones que lo reportaron: lo
mismo en varias sesiones es un entorno roto, no un mal issue.

`itm report` e `itm autopilot report` están permitidos en los permisos de una
sesión manual que escribe `itm init`: una carpeta de trabajo de antes los
recibe con el próximo `itm init`.

### Quién mergea, por lo que hace el cambio

`itm merge` también le pregunta a un clasificador (`itm classify --help`): un
modelo lee el diff del head, aislado (sin herramientas, sin conectores, sin
configuración), y dice si la sesión lo puede mergear o lo mergea la persona,
por lo que cambia: credenciales, permisos, los controles y lo que publica son
de la persona sea cual sea el archivo; un test, un reintento, un mensaje o un
renombre son de la sesión aunque estén en un archivo reservado. Falla
cerrado. Decide solo después de que `itm classify evaluate --part held-out`
pasó sobre pull requests ya mergeados, junto a lo que les pasó (de los que
tocan una ruta reservada, los que da a la sesión no tuvieron más bugs después
que los que no tocan ninguna, que `itm merge` ya mergea solo), y la persona
agregó la fila que imprime a `catalog/classify.tsv`: entonces una decisión de
persona frena el merge, y una de sesión libera las rutas de
`catalog/reserved.tsv` marcadas `kind`. Hasta entonces corre en sombra: su
decisión sale en `itm merge` y en el registro de merges, y no cambia nada. La
decisión de un head se guarda y se reusa solo mientras responde el mismo
modelo: cuando un alias como `sonnet` pasa a un modelo nuevo, se le vuelve a
preguntar a ese, que necesita su propia evaluación y su fila.

La evaluación arma su muestra antes de preguntarle a ningún modelo. Toma todos
los pull requests de la parte que se revirtieron o tuvieron un bug después;
hasta la mitad de los lugares que quedan son para los buenos que tocan una
ruta reservada, y el resto para los demás buenos. En cada grupo el orden es un
digest del repo y el número, así que unos pocos merges nuevos reemplazan como
mucho a esa misma cantidad de la muestra. Como los dos grupos no se toman en
la misma proporción, en las proporciones de bugs cada bueno cuenta por los de
su grupo que no se tomaron. Para comparar dos modelos, `itm classify evaluate
--part held-out --same-as <corrida> --model <modelo>` corre sobre los pull
requests de una corrida anterior (que imprime su nombre al final) y muestra
los dos lado a lado: cuántos dio cada uno a la sesión, en cuáles difieren y
qué les pasó después a esos. Esa corrida solo compara: no aprueba nada.

### Lo que costó ponerse al día con la rama por defecto

Dos sesiones que tocan los mismos archivos chocan al mergear: la segunda trae
la rama por defecto (`itm sync-main`), resuelve el conflicto y vuelve a
correr tests y CI. Para saber si la `## Zone` de los issues vale la pena, al
cerrar una sesión su fila del historial guarda, leído de su transcript:

- cuántas veces corrió `itm sync-main`;
- los minutos y los tokens (los de sus subagentes incluidos) que gastó
  después de tener listo su pull request, su primer intento de `itm merge`,
  y los de toda la sesión, para dar su proporción.

`itm autopilot summary` los muestra por sesión (`[2 sync-main; after ready
14.0 min (30%), 120000 tokens (25%)]`, o `never ready` sin intento de merge)
y en total para el período. Una sesión cuyo transcript no se pudo leer no los
tiene, y una retomada se lee solo cuando se cierra.

El estado está en `.itm/autopilot/`: `sessions/<repo>-<n>/`, `history.jsonl`,
`pause` y `last-pass.json`, entre otros archivos propios.
No se versiona.

Un issue que frenó como `needs-person` se vuelve a tomar cuando borrás su
worktree y su rama y le sacás la etiqueta.

## Lo que una sesión no puede hacer

La sesión corre en su propio worktree, con la marca de arriba. Con ella,
`itm branch`, `itm commit`, `itm sync-main`, `itm push` e `itm merge` se niegan
en otro repo; `itm issue` agrega `manual`; `itm api` no crea issues ni toca
etiquetas; nada agrega `revert`. El hook de permisos del agente aprueba lo que
una sesión manual te preguntaría, y niega `gh`, `curl` y `wget`, los conectores
(MCP), `terraform plan` y `apply`, y editar la carpeta de trabajo fuera de
`repos/`. Los controles vienen del paquete instalado, no del clon
que la sesión edita; las reglas que lee la sesión son la copia de
`.itm/rules/` de la carpeta de trabajo (`itm init` la refresca después de
actualizar); y el autopiloto no lanza ni retoma una sesión mientras la
carpeta de trabajo (si es un repositorio git) está fuera de su rama por
defecto, tiene cambios sin commitear o commits que no están en origin: un
cambio que no se revisó ni se mergeó no juzga a las sesiones. El motivo se ve
en la pasada y en `itm autopilot status`.

La carpeta de trabajo puede sumar sus propias negaciones en
`catalog/autopilot-deny.tsv`: un comando que sus sesiones nunca corren, como
un comando de la nube que corre un script en una máquina remota, que en la
práctica es infraestructura. Dos columnas separadas por TAB, una expresión
regular que se busca en el comando (sin distinguir mayúsculas) y el motivo que
recibe la sesión, con comentarios (`#`) y líneas en blanco:

```
# patrón	motivo
aws\s+ssm\s+send-command	corre un script en la máquina remota: lo hace la persona
```

Solo suma: las negaciones de arriba se controlan antes y siguen valiendo. Una
fila mal formada (que no son dos columnas, una expresión que no compila o una
que coincide con un comando vacío) hace que el hook niegue todo pedido, y la
pasada no lanza ni retoma nada, nombrando la línea; `itm doctor` lo muestra.

## Adaptadores

Un adaptador (`src/issue_to_merge/agents.py`) es lo que el autopiloto necesita
de un agente de código. Da cinco cosas:

| Qué | Método | Contrato |
| --- | --- | --- |
| El comando de una sesión | `command(root, session_id, prompt, model, effort, resume=False)` | Una lista de argumentos: una sesión nueva, o la misma conversación retomada. Nunca una línea de shell |
| El control de permisos | `prepare(root)` y `denials` | Un control del agente mismo, no del texto de la sesión, que niegue `gh-curl-wget`, `work-folder` y `connectors` (`REQUIRED_DENIALS`) |
| El modelo y el esfuerzo | `models` (nivel `small`, `medium`, `large`) y `model_for(request_type)` | Salen de los niveles de las reglas base, o de `catalog/models.tsv` (`use_catalog`) |
| El costo | `cost(session_id)` | Lo que consumió una sesión terminada, o `None` |
| Un presupuesto (opcional) | `budget(state_dir)` | `None`, o `(allowed, reason)`; sin el dato no se lanza nada |

También puede dar `not_launchable(root, launcher)` (por qué no se puede
lanzar ninguna sesión desde esta carpeta de trabajo con este lanzador; la
ronda lo pregunta antes de tomar un issue y antes de reanudar, así un
lanzamiento que fallaría nunca toma uno ni gasta una reanudación), `activity(session_id)` (si el turno terminó y cuándo fue la
última actividad, para detectar una sesión quieta; sin ella solo el tope de
horas la corta) y `environment()` (variables que la sesión necesita, nunca una
credencial). Un agente que les pone el id a sus sesiones da
`agent_id(session_id)` (el id que le dio a la sesión, una vez encontrado: la
ronda lo guarda en el registro) y `bind(session_id, agent_id)` (la ronda se lo
devuelve en cada ronda siguiente, y el adaptador sigue esa sesión y ninguna
otra), y `resume_blocked(session_id)` (por qué la sesión no se puede retomar
ahora pero quizá después: la ronda lo pregunta antes de gastar la retoma).

Fuera del autopiloto, un adaptador puede dar los permisos de una sesión
manual: `manual_settings_path(root)` (el archivo de configuración del propio
agente en la carpeta de trabajo), `write_manual_settings(root)` (lo crea, o
agrega solo lo que falta y conserva las entradas de la persona) y
`manual_settings_problems(root)` (lo que marca `itm doctor`). En Claude Code el mismo archivo lleva los hooks de
una sesión manual (`itm agent-hook`: las reglas clave e `itm update` al
abrirse, las reglas clave después de una compactación, ninguna rama hecha con
git a mano); en una sesión del piloto automático no hacen nada. Un adaptador cuyo
`manual_settings_path` devuelve `None` no los tiene: `itm init` e `itm doctor`
informan sus sesiones manuales como desprotegidas. `manual_notes()` da renglones
que `itm init` e `itm doctor` muestran sobre lo que una sesión manual del
agente recibe de esos permisos y lo que no.

Un adaptador sin archivo de permisos puede abrir sus sesiones manuales con un
comando de itm (`manual_launcher`, Codex: `itm codex`): `itm init` e
`itm doctor` nombran ese comando en vez de informarlas desprotegidas.

**Falla cerrado:** un adaptador cuyo control no puede negar cada cosa de
`REQUIRED_DENIALS` no se lanza (`require_gate`). Una sesión termina corriendo
`itm autopilot finish <n> --merged <pr>` o `--needs-person "<motivo>" --cause
<causa>`, con
cualquier agente; el script lo verifica en GitHub.

El primer adaptador es Claude Code (`ITM_AUTOPILOT_AGENT=claude`), con su hook
de permisos (`itm autopilot permission`, que llama el agente). Sus valores:
`ITM_AUTOPILOT_CLAUDE_COMMAND` (el ejecutable, `claude`),
`ITM_AUTOPILOT_CLAUDE_SMALL`, `_MEDIUM` y `_LARGE` (el modelo de cada nivel,
`haiku`, `sonnet` y `opus` por defecto; ganan sobre una fila `level` de
`catalog/models.tsv`) e `ITM_AUTOPILOT_WEEKLY_CAP` (un
porcentaje del uso semanal de la suscripción desde el cual no se lanza nada;
apagado por defecto). Para sumar otro agente, escribí su adaptador, registralo
en `ADAPTERS` y probá su control con las pruebas de `tests/test_agents.py`.

### Codex

El segundo adaptador es el CLI de Codex (`ITM_AUTOPILOT_AGENT=codex`, e
`ITM_AGENT=codex` para `itm sessions watch`), en `src/issue_to_merge/codex.py`,
probado con codex-cli 0.177.4. Sus valores: `ITM_AUTOPILOT_CODEX_COMMAND` (el
ejecutable, `codex`) e `ITM_AUTOPILOT_CODEX_SMALL`, `_MEDIUM` y `_LARGE`
(`gpt-6-luna`, `gpt-6.2-sol` y `gpt-6.3-astra` por defecto; ganan sobre una
fila `level` de `catalog/models.tsv`). El esfuerzo va como
`model_reasoning_effort` de Codex, con los mismos nombres.

| Qué | Cómo |
| --- | --- |
| La sesión | El Codex interactivo, `codex [PROMPT]`, con `--sandbox danger-full-access` y `--ask-for-approval never` (como el modo auto de Claude Code: nadie contesta una pregunta), y la carpeta de trabajo de confianza para esa corrida (`-c projects=...`), así no frena a preguntar |
| El control de permisos | `-c hooks.PreToolUse=...` y `hooks.PermissionRequest`, sin matcher: `itm autopilot permission --agent codex` corre antes de cada llamada a una herramienta y deniega con las mismas reglas que el hook de Claude Code (un comando del shell se lee como un comando de Bash, cada archivo de un parche como una edición, una herramienta `mcp__` como un conector). Va en la línea de comando, nunca en un archivo de la persona; `--enable hooks` prende los hooks aunque la configuración de la persona los apague, y `--dangerously-bypass-hook-trust` lo corre sin esperar que la persona lo apruebe. Un pedido de una herramienta de shell (`exec_command`, `shell`, `write_stdin`...) sin un comando que pueda leer se deniega. Sin la marca de la sesión igual decide: nunca deja pasar un pedido por no tenerla, ni uno sin herramienta. Si el hook falla o no llega a correr (el intérprete, el paquete), termina con código 2, que Codex toma como un bloqueo para cualquiera de los dos eventos. Saltear la confianza también correría cualquier hook de una capa de proyecto, así que una carpeta de trabajo con un `.codex/` en una capa de proyecto no se lanza ni se reanuda, sin leer qué tiene: las capas son las carpetas desde la primera hacia arriba con `.git` hasta la carpeta de trabajo (todas hasta la raíz del disco si no hay `.git`), y la marca de raíz va fija en la línea de comando (`-c project_root_markers=[".git"]`) para que Codex lea esas mismas. La carpeta de Codex de la persona no cuenta. Un repo de `repos/` no es una capa de una sesión que arranca en la carpeta de trabajo |
| Sin conectores | El hook deniega cualquier herramienta `mcp__`: eso es lo que sostiene. Encima, `-c mcp_servers={}` y `--disable` de `apps`, `plugins`, `remote_plugin`, el navegador y el uso de la computadora, para que no se ofrezcan |
| Cada llamada por el hook | En Codex 0.177 el modelo llama a sus herramientas desde el modo de código (`exec`): el shell (`exec_command`) y `apply_patch` adentro igual pasan por el hook una por una, probado en una sesión real. `--disable unified_exec` (terminales que reciben entrada después): cada llamada al shell es un comando que el hook lee entero |
| El id de la sesión | Codex no acepta uno de antemano: itm escribe el suyo al final del primer prompt (`[itm session <uuid>]`) y busca el rollout cuyo primer mensaje de la tarea (después del contexto que registra Codex) termina con él, en `~/.codex/sessions` (o `$CODEX_HOME/sessions`). La primera vez que la encuentra, su id de Codex va al registro, y desde ahí solo se sigue esa sesión: una bifurcación (otra sesión con una copia de la primera tarea, etiqueta incluida) nunca se sigue, se costea ni se reanuda. Antes de eso, con más de una sesión con la etiqueta, no toma ninguna (falla cerrado), y la reanudación espera sin gastarse. Reanudar es `codex resume <id de Codex> <prompt>`, con las mismas opciones |
| El costo | Los tokens de las líneas `token_usage_record` del rollout de la sesión y de los de sus subagentes (cada respuesta una vez). Codex no registra precio: `cost_usd` queda vacío e `itm autopilot summary` muestra solo los tokens |
| La actividad | El turno terminó cuando el último evento de turno de su rollout es `task_complete`; la última actividad es cuando se escribió por última vez un rollout de la sesión |
| Los auxiliares | Los de una sesión de Claude Code, de los mismos archivos (`helpers.py`), escritos antes de cada lanzamiento y cada reanudación (nada con `ITM_AGENT=none`). Las skills `development` y `request` en `.agents/skills/` de la carpeta de trabajo, donde Codex lee las skills de un proyecto, tal cual (un archivo que la persona editó se conserva, como hace `itm init`). Los agentes ayudantes `explorer`, `output-reader` y `reviewer` como roles de subagentes, `-c agents={...}` (la tabla entera para esa corrida: no se ofrecen los roles propios de la persona): cada uno con las instrucciones de su definición, el modelo de Codex de su nivel (`haiku` es `small`, `sonnet` es `medium`), su esfuerzo y `sandbox_mode = "read-only"`, en un archivo de `.itm/autopilot/codex-agents/`; Codex no tiene una herramienta que solo lea, así que a un lector se le dice que lea por el shell con comandos que solo leen. Un `.agents/skills/` que Codex leería como del proyecto y que no es el de la carpeta de trabajo (uno en una carpeta de arriba, sin `.git` en la carpeta de trabajo) ni el de la persona (`~/.agents`) frena el lanzamiento, como un `.codex/`: un repo no trae sus skills a una sesión. Comprobado en una sesión real: citó la skill `development` y corrió `reviewer`, que leyó el diff y el código e informó el bug |
| La pantalla | `itm sessions watch` e `itm autopilot status` conocen la pantalla de Codex: el diálogo de aprobación, `Working (12s • esc to interrupt)`, la línea para la persona después de la viñeta `•` (contestada por un mensaje nuevo de la sesión o por uno de la persona, no por el texto de ejemplo del compositor) y las terminales en segundo plano |

Una sesión manual: `itm codex` (en vez de `codex`), en la carpeta de trabajo o
en cualquier carpeta adentro (un clon de `repos/`, un worktree), abre el Codex
interactivo con la misma protección que una sesión del autopiloto, sin
escribir nada en `~/.codex/config.toml`:

| Qué | Cómo |
| --- | --- |
| Las reglas de la carpeta de trabajo | `project_root_markers=["itm.env"]`: el proyecto es la carpeta de trabajo, así que Codex lee su `AGENTS.md`, y el de cada carpeta hasta la actual, también desde `repos/<repo>` (con su marcador por defecto, `.git`, pararía en la raíz del repo) |
| El hook de permisos | `itm autopilot permission --agent codex --manual` en cada llamada a una herramienta, cerrado ante una falla (código de salida 2 si no puede correr). Niega lo que niega el hook del autopiloto (`gh`, `curl` y `wget`, `terraform plan` y `apply`, los conectores, `catalog/autopilot-deny.tsv`), con la regla `work-folder` de una sesión manual (la herramienta de parches edita solo `repos/`, `journal/`, `.itm/wt/` y la carpeta temporal, y nunca un `.git/`, `.codex/`, `.claude/` o `.agents/` adentro), más la lista deny de una sesión manual de Claude Code: sus entradas de comandos (el entorno, la URL de un remoto, saltear los hooks de git...) en cada comando simple, también después de asignaciones y prefijos (`FOO=1`, `time`, `sudo`), con la carpeta y las comillas del programa sacadas, y adentro de lo que corren `bash -c`, `sh -c` o `eval`; sus entradas de archivos (`.env`, `*.pem`, `~/.ssh/`..., y `/proc/*/environ`) en una edición, en la ruta de otra herramienta y en las palabras de un comando de la shell, con `~` y las variables expandidas y las redirecciones cortadas, salvo `itm show-config` e `itm terraform-state` (enmascaran lo que leen). Lee las palabras de un comando: una ruta que se arma mientras corre (un glob, `find -exec`) no se ve. También niega una rama creada con git a mano en un repo de la carpeta de trabajo (`git switch -c`...), y nombra el `itm branch` que corresponde. Con la marca de una sesión del autopiloto, se suman sus reglas |
| Sin aprobaciones | `--ask-for-approval never` y `--sandbox danger-full-access`: lo que el hook no niega corre, como una sesión de Claude Code en modo auto; los hooks de Codex no pueden preguntarle a la persona (un hook `PreToolUse` solo niega), así que lo que una sesión manual de Claude Code pregunta (`git push`, `itm comment`...) corre |
| La confianza del hook | `--dangerously-bypass-hook-trust` para esta corrida, con el hook escrito en su línea de comandos; no abre si una carpeta desde la de trabajo hasta la actual tiene un `.codex/` propio, que Codex leería como capa de proyecto y cuyos hooks correría. La carpeta de trabajo es un proyecto de confianza solo para esta corrida |
| Sin conectores | `mcp_servers={}` y apagadas las funciones de apps, plugins, el navegador y el uso de la computadora, como en una sesión del autopiloto |
| Los auxiliares | Las skills en `.agents/skills/` de la carpeta de trabajo y los agentes ayudantes como roles, como en una sesión del autopiloto, escritos antes de que Codex abra (no con `--dry-run`). Codex lee las skills de la carpeta de trabajo desde cualquier carpeta de adentro; se niega a abrir cuando una carpeta debajo de la carpeta de trabajo hasta la actual (un repo, `repos/`) tiene un `.agents/skills/` propio, y el hook deniega editar un `.agents/` dentro de un repo. Comprobado en una sesión real abierta en un clon: la skill `development` y `reviewer` |

`--model`, `--effort`, `--resume <id o nombre>` y un primer prompt pasan a
Codex; `--dry-run` imprime la línea de comandos. `itm init` e `itm doctor`
dicen que una sesión manual se abre con `itm codex`; un `codex` a secas no
recibe nada de esto. Lo que una sesión de Claude Code recibe sola y una de
Codex no: las reglas clave en su contexto al abrirse y después de una
compactación, e `itm update` al abrirse. Ahí, `AGENTS.md` sigue pidiendo las
dos cosas.

Lo que no hace:

- **El tope semanal:** Codex no tiene una llamada que lea el uso de la semana
  antes de lanzar. Con `ITM_AUTOPILOT_WEEKLY_CAP` puesto no se lanza nada;
  sacalo para lanzar sesiones de Codex sin tope.
- **Las cifras de ponerse al día** de `itm autopilot summary` (`sync-main` y
  los minutos después del primer `itm merge`): solo Claude Code.
- **El clasificador de `itm merge`:** no corre con Codex; un agente que no
  puede clasificar le da todo pull request a la persona.
- **El lanzador `headless`:** el Codex interactivo necesita una terminal; usá
  `tmux` o `command`. Con `headless`, y con un `.codex/` en una capa de
  proyecto, la ronda no toma ningún issue ni reanuda ninguna sesión, y dice
  por qué (una reanudación que no se hizo no se gasta).
- Un comando que escribe por el shell (una redirección, `sed -i`) no se lee
  como una edición, igual que con Claude Code: la regla cubre la herramienta
  de parches. Un parche escrito por el shell (`apply_patch <<'EOF'`) se lee
  como tal solo cuando Codex lo intercepta y se lo pasa al hook como parche.

### Grok Build

El tercer adaptador es Grok Build (`ITM_AUTOPILOT_AGENT=grok`, e
`ITM_AGENT=grok` para `itm sessions watch`), en `src/issue_to_merge/grok.py`,
probado con grok 2.0.21. Sus valores: `ITM_AUTOPILOT_GROK_COMMAND` (el
ejecutable, `grok`) e `ITM_AUTOPILOT_GROK_SMALL`, `_MEDIUM` y `_LARGE`
(`grok-4.6`, `grok-4.7` y `claude-opus-5-6` por defecto; ganan sobre una fila
`level` de `catalog/models.tsv`). Grok Build sirve modelos de varios
proveedores (`grok models` los lista): un nivel puede nombrar cualquiera,
siempre que el plan lo incluya (si no, Grok le pregunta a la persona, y el
vigilante informa esa sesión como esperando a la persona). El esfuerzo va como
`--reasoning-effort`, con los mismos nombres.

| Qué | Cómo |
| --- | --- |
| La sesión | El Grok interactivo, `grok --session-id <uuid> [PROMPT]`, con `-m <modelo>`, `--permission-mode dontAsk`, `--trust` y `--no-memory`; reglas allow para leer, buscar, el shell, los subagentes, la web y editar solo en `repos/` de la carpeta de trabajo y en la carpeta temporal (solo `repos/` cuando la carpeta temporal contiene a la de trabajo) |
| Su propio home | Cada sesión corre con `GROK_HOME` en `.itm/autopilot/grok-home` de la carpeta de trabajo (fuera de git: la carpeta queda limpia), con el login de la persona pasado por su ruta (`GROK_AUTH_PATH`; itm nunca lee el archivo). itm escribe ese home antes de cada lanzamiento: la carpeta de trabajo como confiable, las actualizaciones automáticas apagadas, los servidores MCP de Claude y de Cursor apagados (`[compat.*] mcps = false`), los conectores MCP administrados de la cuenta y sus herramientas de gateway apagados (`[managed_mcps]`), los workflows y la memoria apagados, y el hook de permisos. El `disabled-hooks` del home (los hooks apagados en `/hooks`, que `grok inspect` no muestra) se borra antes de cada lanzamiento y reanudación. Las variables de Grok que cambian su configuración, su confianza, sus hooks, sus permisos o sus conectores (`GROK_CONFIG`, `GROK_FOLDER_TRUST`, `GROK_CURSOR_HOOK_ENTRIES`, `GROK_MANAGED_MCPS_ENABLED` y parecidas) van con valores fijos en la sesión y en el chequeo, y cualquier otra variable `GROK_` va vacía en los dos, así los dos ven el mismo Grok. Los hooks de Claude del usuario, que Grok lee, siguen corriendo, igual que en una sesión de Claude Code |
| La puerta de permisos | Las reglas del propio Grok en la línea de comandos niegan `gh`, `curl` y `wget` (también por ruta o dentro de `bash -c`) por sí solas, y además el `terraform plan` y `apply` simples, toda herramienta `mcp__` y leer el `auth.json` de la persona. El hook `PreToolUse` de su home, sin matcher, corre `itm autopilot permission --agent grok` (el programa y sus argumentos, sin shell, con el `-I` de Python para que un módulo dejado en la carpeta de trabajo no reemplace al paquete) antes de cada llamada a una herramienta y niega con las mismas reglas que el hook de Claude Code: un comando de shell como comando de Bash, cada herramienta de archivos (`write`, `search_replace`, `Write`, `StrReplace`, `Delete`...) como edición, también con la ruta que resolvió Grok, cualquier otra herramienta que nombre rutas (salvo las que solo leen) como edición de cada una, una herramienta `mcp__` o `servidor__herramienta` o un despachador de MCP como conector, y se niegan la herramienta de código (`Execute`) y un pedido que no puede leer entero (truncado, sin herramienta). Tiene `failClosed = true`: si el hook no arranca o falla, Grok rechaza la llamada (probado en una sesión real: todas las llamadas rechazadas). Las ediciones fuera de `repos/` las sostiene el hook: en una terminal, `dontAsk` pregunta antes de esa edición en lugar de rechazarla |
| Lo que carga su home | Antes de cada lanzamiento o reanudación, `grok inspect --json` desde la carpeta de trabajo, con ese home: la carpeta confiable, nuestro hook cargado desde el home una sola vez y ningún otro hook de ahí, ningún servidor MCP, ningún hook del proyecto (un hook de `.grok/` o `.claude/` de la carpeta de trabajo) salvo los dos de una sesión manual que escribe `itm init`, que acá no hacen nada, ninguna capa de configuración de la carpeta de trabajo ninguna política que deje solo los hooks administrados (`allow_managed_hooks_only`, que saltearía el nuestro), ningún archivo de settings de Claude que Grok pueda leer (los que lista y sus vecinos, el del usuario, el administrado y el `.claude/` de la carpeta de trabajo y de cada carpeta de arriba) con una regla allow para toda herramienta, una herramienta MCP o editar fuera de `repos/` y de la carpeta temporal, o con un `defaultMode` que no sea `default`, `dontAsk`, `plan` o `auto` (`bypassPermissions` permite toda herramienta), y ninguna definición de agente que declare `mcpServers`, hooks o un `permissionMode` así. Un plugin que encuentra prendido (de la persona, o uno de Claude que lee) se apaga en ese home, sigue apagado en los lanzamientos siguientes, y el chequeo vuelve a correr; si algo sigue ahí, no se lanza ni se reanuda nada, y la ronda dice por qué |
| El id de la sesión | Grok lo toma de entrada: `--session-id <uuid>` para una sesión nueva y `--resume <uuid>` para retomarla, el mismo id, con las mismas opciones |
| El costo | `grok usage <id>` con ese home: los tokens de cada modelo que usó la sesión (entrada sin la parte en caché, en caché, creación de caché, salida) y el precio en dólares solo cuando Grok lo informa (`costUsdTicks`; con una suscripción no lo informa) |
| La actividad | La transcripción de la sesión en ese home (`agent-host/projects/*/agent-transcripts/<id>/<id>.jsonl`): el turno terminó cuando el último mensaje es del agente y solo con texto; la última actividad es cuando se escribió por última vez |
| Los auxiliares | Grok lee las skills y los agentes ayudantes de `.claude/` tal cual, también con el home de la sesión (comprobado en una sesión real: la skill `development` y `reviewer`, con los controles de lo que carga su home en verde). Un agente ayudante nombra un modelo de Claude Code (`haiku`, `sonnet`), que un plan de Grok puede no incluir (Grok entonces se niega a lanzarlo): `--rules` le dice a la sesión el modelo de Grok del nivel de cada uno (`explorer` y `output-reader` con el de `small`, `reviewer` con el de `medium`), y lo lanza con ese |
| El tope semanal | `grok usage --json` da la parte de la semana usada (`usedPercent`) y cuándo se reinicia; con `ITM_AUTOPILOT_WEEKLY_CAP`, no se lanza nada desde esa parte en adelante, ni si no se puede leer |
| La pantalla | `itm sessions watch` e `itm autopilot status` conocen la pantalla de Grok: la tarjeta de aprobación (`3 (●) Yes, proceed`, `2/4:select`), otra tarjeta que le pregunta a la persona (un modelo que el plan no incluye), la fila de estado con su spinner y `[stop]`, la línea para la persona (contestada por un mensaje nuevo de la sesión o un prompt de la persona) y la fila de lo que corre de fondo (`◎ 1 command · 2 monitors still running`) |

Lo que no hace:

- **Las cifras de ponerse al día** de `itm autopilot summary`: solo Claude
  Code.
- **Los frenos que solo se preguntaron en la terminal:** su transcript no
  tiene horas; cuentan los registrados con `finish`.
- **El clasificador de `itm merge`:** no corre con Grok; un agente que no
  puede clasificar le da todo pull request a la persona.
- **Los servidores MCP de un plugin:** los plugins se apagan en el home de la
  sesión, y una carpeta de trabajo cuyo Grok igual carga uno, o cualquier
  servidor MCP, no se lanza.
- **El lanzador `headless`:** el Grok interactivo necesita una terminal; usá
  `tmux` o `command`.
- **Una sesión manual:** `itm init` escribe el mismo `.claude/settings.json`
  que para Claude Code, que Grok lee (sus reglas deny, ask y allow), con
  `AGENTS.md`, `CLAUDE.md` y los agentes ayudantes y las skills de `.claude/`
  (un agente ayudante nombra un modelo de Claude Code: con un plan que no lo
  incluye, la sesión tiene que lanzarlo con un modelo de Grok). No tiene el
  modo auto de Claude Code: lo que ninguna regla decide va al modo
  propio de Grok (auto-review por defecto), y en always-approve una regla ask
  pregunta solo por un comando de shell. `itm init` e `itm doctor` lo dicen.
  De los hooks de ese archivo, en una carpeta en la que Grok confía, corre el
  que frena una rama creada con git a mano, e `itm update` al abrirse la
  sesión, pero no las reglas clave: según su documentación, lo que imprime un
  hook `SessionStart` no llega al modelo, y no corre después de una
  compactación. Ahí, `AGENTS.md` sigue pidiendo leer las reglas base.
- Un comando que escribe por el shell (una redirección, `sed -i`) no se lee
  como una edición, igual que con Claude Code: la regla cubre las
  herramientas de archivos.
