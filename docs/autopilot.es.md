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
   | `depends-on=<título>\|...`, `zone=<título>\|...` | Otros títulos que se leen como `## Depends on` y `## Zone` (para issues escritos en otro idioma) |
   | `label-<rol>=<nombre>` | El nombre de una etiqueta del repo. Los roles son `manual`, `on-hold`, `in-progress`, `needs-person` y `revert` |

   Las líneas que empiezan con `#` son comentarios. Una fila mal formada frena
   el autopiloto: no se toma nada de un catálogo que no se puede leer entero.

2. Los valores globales van en `itm.env` (o `.itm/config.env`):

   | Variable | Por defecto | Qué es |
   | --- | --- | --- |
   | `ITM_AUTOPILOT_SESSIONS` | 2 | Sesiones a la vez, en total |
   | `ITM_AUTOPILOT_HOURS` | 2 | Horas que puede correr una sesión antes de cortarla |
   | `ITM_AUTOPILOT_QUIET` | 20 | Minutos que puede quedar quieta una sesión cuyo turno terminó sin `finish` |
   | `ITM_AUTOPILOT_DAILY` | 10 | Issues lanzados por día, como mucho |
   | `ITM_AUTOPILOT_LAUNCHER` | `tmux` si está instalado | `tmux` o `headless` ([lanzadores](#lanzadores)) |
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

Un issue espera a los que nombra bajo `## Depends on` (números como `#12, #13`)
hasta que estén hechos, y a una sesión que ya corre sobre la misma `## Zone`
(rutas entre comillas invertidas). Las dos fallan cerradas: un número que no
puede resolver, o una sección con texto y sin ningún `#N`, deja el issue
esperando, con el motivo. `revert` en un pull request mergeado, puesta por un
aprobador, lanza una sesión que lo revierte; su pull request lleva una sección
`## Retro`: por qué pasó el cambio revertido y el control que lo hubiera
frenado.

`itm issue`, en un repo del autopiloto, frena un issue que tomaría y no tiene
`## Acceptance criteria` con al menos un renglón (o lleva `manual`), y desde
una sesión del autopiloto un issue siempre lleva `manual`: el autopiloto no se
alimenta solo.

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

Un lanzador abre una sesión, dice si está viva y la cierra; nunca lee la
pantalla. Los dos arrancan `itm autopilot _run <repo>@<n>` (un envoltorio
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

Una sesión que nadie ve es una decisión de la persona: `headless` se usa solo
con `ITM_AUTOPILOT_LAUNCHER=headless`. Sin tmux y sin esa variable no se lanza
nada.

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
  (algo está roto: el agente, su login), y no lanza con el tope diario
  alcanzado, con la carpeta de trabajo fuera de su rama por defecto, sucia o
  con commits sin pushear, o con el presupuesto del agente agotado. Una sesión que pasa `ITM_AUTOPILOT_HOURS` se corta y su issue queda
  `needs-person`.
- `itm autopilot status` (qué se tomaría), `itm autopilot summary [--days N]
  [--quality]` (qué hizo, qué lo frenó, el costo y si lo mergeado acertó) y la
  línea del autopiloto de `itm doctor`, que lee la última pasada sin red.

### Si los merges acertaron

Para decidir con datos qué puede mergear solo `itm merge`, `itm autopilot
summary` termina con la calidad de lo que mergeó solo el autopiloto y de todo
lo que mergeó `itm merge`:

- `itm merge` anota cada merge en `.itm/merges.jsonl`: las vueltas de CI (los
  heads distintos de la rama que corrieron el CI del pull request), las horas
  desde que se abrió el pull request hasta el merge, la versión con que corrió
  y la sesión del autopiloto, si la hay.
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
  que causó.

El estado está en `.itm/autopilot/`: `sessions/<repo>-<n>/`, `history.jsonl`,
`launches.jsonl`, `pause` y `last-pass.json`, entre otros archivos propios.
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

También puede dar `activity(session_id)` (si el turno terminó y cuándo fue la
última actividad, para detectar una sesión quieta; sin ella solo el tope de
horas la corta) y `environment()` (variables que la sesión necesita, nunca una
credencial).

Fuera del autopiloto, un adaptador puede dar los permisos de una sesión
manual: `manual_settings_path(root)` (el archivo de configuración del propio
agente en la carpeta de trabajo), `write_manual_settings(root)` (lo crea, o
agrega solo lo que falta y conserva las entradas de la persona) y
`manual_settings_problems(root)` (lo que marca `itm doctor`). Un adaptador cuyo
`manual_settings_path` devuelve `None` no los tiene: `itm init` e `itm doctor`
informan sus sesiones manuales como desprotegidas.

**Falla cerrado:** un adaptador cuyo control no puede negar cada cosa de
`REQUIRED_DENIALS` no se lanza (`require_gate`). Una sesión termina corriendo
`itm autopilot finish <n> --merged <pr>` o `--needs-person "<motivo>"`, con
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
