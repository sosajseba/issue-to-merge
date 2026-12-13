# Instancias del entorno local

*[English](instances.md)*

Varias sesiones de agentes pueden trabajar a la vez sobre el mismo repo,
cada una en su worktree (`itm branch <repo> --branch fix/<n>-<slug> --worktree`).
El worktree aísla el código; el entorno local no: dos sesiones que corren
sus tests contra la misma base, los mismos buckets o los mismos puertos se
pisan. Las instancias lo resuelven. Cada worktree recibe un número del 1 al
9, y el repo crea, para ese número, su propia base, sus buckets y sus
puertos.

issue-to-merge elige el número, lo guarda y lo pasa. El repo hace el
trabajo, con un contrato chico que cualquier repo puede cumplir con un
script.

## El contrato

Declarás el repo en `catalog/instances.tsv` de tu carpeta de trabajo: tres
columnas separadas por TAB, y una cuarta si el repo tiene `--seed`.

```
# repo	script	variable de la URL (- si no hay)	entrada de la siembra (opcional)
my-app	dev.sh	APP_URL	psql
```

O el repo se declara a sí mismo, para toda carpeta de trabajo que lo clone:
la misma fila sin el repo, en `.itm/catalog/instances.tsv` del repo (se lee
de su clon en `repos/`). Entonces una fila de la carpeta para ese repo tiene
que decir lo mismo, o todo comando que usa instancias se niega; `itm init` e
`itm update` avisan cuando repite la del repo y se puede borrar.

- **script**: una ruta dentro del repo, con barras normales (un enlace que
  apunta afuera se niega). Un `.sh` corre con bash (en Windows, el de Git
  for Windows, nunca el de WSL), un `.py` con el Python que corre itm, y
  cualquier otro de forma directa. Corre con la copia del repo como carpeta
  actual, con un tiempo límite por llamada.
- **variable de la URL**: la variable de `--env` que tiene la dirección de
  la app, para los comandos que la abren en un navegador; `-` si no hay. Un
  repo que sirve más de un frente (una app y una consola de administración,
  cada una en su puerto) pone sus variables separadas por comas, primero la
  de siempre: `APP_URL,CONSOLE_URL`. Un nombre vacío o repetido se niega.
- **entrada de la siembra**: qué hace `--seed` con el archivo, para
  `itm seed`. `psql` si se lo pasa a psql (`psql -f -`,
  `docker exec -i ... psql`): itm revisa el archivo antes (abajo). `other`
  si lo lee de otra forma (sqlite3, una llamada HTTP) y revisarlo es asunto
  suyo. Sin esta columna, `itm seed` se niega: no puede saber si el archivo
  llega a una shell. Los demás comandos no la necesitan.

El script entiende estas llamadas. `N` va del 1 al 9; `0` es el entorno de
siempre, el que usa el clon.

| Llamada | Obligatoria | Qué hace el repo |
| --- | --- | --- |
| `--instance N --prepare` | sí | Crea, migra y siembra lo que necesita la instancia N: una base `<nombre>_N`, buckets con `-N`, puertos corridos según N. Sale con 0 cuando está lista. |
| `--instance N --env` | sí | Imprime, una por línea, `CLAVE=valor` con lo que necesitan los tests y la app de la instancia N (la URL de la base, los puertos, la dirección de la app). No crea nada. |
| `--instance N --remove` | sí | Borra todo lo de la instancia N. Sale bien si no hay nada para borrar: itm la corre antes de cada `--prepare`, para limpiar lo que dejó otra copia con el mismo número. Anda desde cualquier copia del repo: después de un merge, la limpieza la corre desde el clon, cuando el worktree ya no está. |
| `--instance N --seed` | no | Aplica a la instancia N lo que llega por la entrada estándar (un SQL, datos de prueba). La usa `itm seed`. |
| `--instance N --up` / `--down` | no | Levanta la app de la instancia N en segundo plano (y vuelve cuando contesta), o la baja. `--up` falla si ya está arriba: así quien la llama sabe que la levantó él, y solo entonces la baja. La usa `itm verify`. |
| `--instance N --status` | no | Sale con 0 si la app de la instancia N está arriba, con 3 si está abajo, y con otro código si está a medias o su puerto lo tiene otro. La usa `itm verify`. |

Reglas para el script:

- No guarda nada en el worktree: el número lo guarda itm. Los datos van
  donde los guardan los servicios compartidos (el servidor de base, el
  almacén de buckets, una carpeta compartida), así el worktree queda limpio
  y se puede quitar después del merge.
  Lo que el script sí guarda en el worktree, ignorado por git (una carpeta
  de estado como `.dev/`), se toma como regenerable: no retiene un
  worktree ya mergeado, y se borra con él. Un archivo de configuración
  local (`.env`, `.env.*`, `*.env`, `*.local`) sí lo retiene, salvo que sea
  igual, byte a byte, al del clon (la copia que hace `itm branch --worktree`).
- Nunca toca el entorno de siempre desde una llamada con `N` del 1 al 9.
- `--env` imprime valores que pueden ser secretos (una URL con clave): itm
  los lee dentro de su proceso, nunca los imprime ni los pasa en una línea
  de comandos. Lo que el script imprime en las otras llamadas se muestra
  sin esos valores y sin las líneas que parecen una credencial; la salida
  entera queda en `.itm/outputs/`, en esta máquina. Si `--env` falla, sus
  líneas `CLAVE=valor` no se muestran nunca, solo el resto.
- Sale con algo distinto de 0 cuando falla, con el motivo en la salida de
  errores. itm dice entonces que el script de la copia no respondió a este
  contrato, nombra la llamada y cita las primeras líneas de lo que imprimió:
  una copia que salió antes de que su repo adoptara el contrato muestra el
  texto de uso del propio script, y así se reconoce.

## Qué hace issue-to-merge

- `itm instance <repo>@<n>`: elige el número libre más bajo y escribe su
  reserva en `.itm/instances/` con un candado, así dos sesiones que
  arrancan a la vez nunca toman el mismo. Después corre `--remove` y
  `--prepare` en el worktree, con la salida en `.itm/outputs/`, y marca la
  reserva como preparada. Si preparar falla, la reserva queda y la próxima
  corrida prepara el mismo número.
- `itm test <repo>@<n> -- <comando>`: corre los tests con el entorno de
  prueba del repo (`.itm/test-env/<repo>.env`, que escribe la persona) y las
  variables de `--env` encima. Una corrida de tests a la vez por instancia;
  `itm mutate` hace lo mismo.
- `catalog/serial-suites.tsv` (repo, carpeta, motivo), o el
  `.itm/catalog/serial-suites.tsv` del repo (carpeta, motivo), los dos juntos:
  la suite entera de esa carpeta corre de a una por repo, aunque sean
  instancias distintas, por lo que una instancia no aísla. Un filtro de un solo test (`go test -run`,
  `pytest -k` o `ruta::test`, `jest`/`vitest -t`) no es la suite entera.
- `itm verify <repo>@<n> <ruta>`: levanta la app de la copia si está abajo
  (`--status`, `--up`), captura la página con el Playwright del repo (anchos,
  temas, pasos, accesibilidad) y la baja al terminar. Antes de levantar nada
  frena, nombrando el paquete y el `npm ci` que hay que correr, si una
  dependencia de un `package.json` no está en `node_modules` o tiene otra
  versión que la de `package-lock.json` (en la copia y en sus carpetas que
  tengan los dos archivos). Si está a medias, o es de otro, frena sin
  tocarla. Con varias apps declaradas, `--app <VARIABLE>` elige cuál se
  captura (`itm verify my-app@3 /settings --app CONSOLE_URL`), y sin él la
  primera; una variable que no está en la fila frena antes de levantar nada.
  Una dirección entera se acepta si es de una de las apps de la fila
  (esquema, host y puerto), y se captura como esa app. Las URLs de las apps
  se muestran; cualquier otro valor de `--env` sigue oculto. `--up`,
  `--down` y `--status` son por instancia, no por app.
- `itm seed <repo>@<n> <archivo>`: corre `--seed` con el archivo en la
  entrada estándar, contra la instancia de la copia. Con la entrada `psql`,
  antes lee el archivo como psql y lo rechaza entero, con la línea, si trae
  algo con que psql corre un comando del sistema: `\!`, una salida a un
  pipe (`\o |cmd`, `\g |cmd`, `\w |cmd`), comillas invertidas en un
  metacomando, `\copy ... program`, el editor (`\e`), `\i` o `\ir` (otro
  archivo que nadie revisó) o una variable sin comillas (`:nombre`, cuyo
  valor psql vuelve a leer como si estuviera en el archivo). Las variables
  con comillas (`:'nombre'`, `:"nombre"`), `\set`, `\gset`, `\echo` e
  `\if` siguen andando; los textos, las comillas de dólar y los comentarios
  no cuentan. Un archivo que no es UTF-8 se rechaza. `COPY ... FROM PROGRAM`
  del lado del servidor es SQL, no psql: un control de texto no lo cierra;
  lo cierra un `--seed` que no se conecta como superusuario.
- Desde ahí, cada comando que usa el entorno de una copia toma su instancia
  solo. Una copia nunca corre contra la instancia de otra: un `--instance`
  que no es el suyo se niega. Un worktree sin su instancia también se niega:
  nunca cae en el entorno de siempre, que es del clon y de todas las demás
  sesiones.
- Cuando la limpieza quita un worktree ya mergeado, después corre
  `--remove` desde el clon y borra la reserva; si falla, la reserva queda y
  la próxima copia que tome el número empieza con un `--remove`. Un PR cerrado sin merge:
  `itm instance <repo>@<n> --remove`.
- `itm doctor` lista las reservas y marca las que perdieron su worktree;
  `itm instance --list` también las lista.

## Lo que una instancia no aísla

Lo que es de todo el servidor: roles o usuarios de un servidor de base,
colas globales, un proceso que solo puede correr una copia. Si dos
instancias igual chocan ahí, los tests de ese repo tienen que nombrar esas
cosas con la instancia, o correr de a uno: una fila en
`catalog/serial-suites.tsv`, con su motivo, hasta que el repo lo arregle.

## Un ejemplo

[`examples/instances-demo/`](../examples/instances-demo/) es un repo mínimo
que cumple el contrato con la biblioteca estándar: cada instancia es un
archivo SQLite en una carpeta compartida y un puerto. Sus tests leen
`DEMO_DB`.
