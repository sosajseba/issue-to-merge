# issue-to-merge

[Read in English](README.md)

**Entrega con controles para agentes de código.** De un issue a un pull
request mergeado, con controles que fallan cerrados y que ningún agente puede
esquivar con argumentos.

Los agentes de código ya escriben buen código. Lo que todavía falta es lo que
viene después del código: la rama, el commit, el push, el pull request, el CI
y el merge, con las mismas garantías cada vez, sin importar qué agente (o qué
persona) esté al teclado. issue-to-merge es esa capa. Las reglas viven en
hooks de git y en una herramienta de línea de comandos, no en un prompt: si el
próximo paso está permitido lo decide la herramienta, no el modelo.

> **Estado: en construcción.** La primera versión ya tiene el paquete,
> `itm init`, las reglas base, `itm show-config`, el motor de políticas, la
> máscara, el almacén de credenciales, los hooks de git (`itm hooks`), los
> clientes de git y de GitHub, los candados, la limpieza de ramas, los extras
> (`itm mutate`, `itm local`, `itm pdf`, `itm terraform-state`, `itm usage`,
> `itm measure`), `itm setup`, `itm credentials`, `itm doctor`, el circuito
> entero (`itm catalog`, `itm clone`, `itm branch`, `itm commit`, `itm push`,
> `itm sync-main`, `itm update-repos`, `itm audit`, `itm ci`, `itm merge`,
> `itm review`, `itm issue`, `itm comment`, `itm read`, `itm api`), el CI y
> las instancias del entorno local (`itm instance`, `itm seed`, `itm test`, `itm verify`, ver
> [docs/instances.es.md](docs/instances.es.md)). El resto de los comandos de
> abajo se están portando, un pull
> request a la vez, desde un workspace privado con el que se construye todos
> los días un producto real con agentes. Ver la [hoja de ruta](#hoja-de-ruta).

## Qué hace

- **Hooks de git que fallan cerrados, para cualquier agente o persona.**
  Identidad, solo ramas de trabajo (nunca un commit en `main`), sin
  credenciales ni rutas locales de la máquina en el contenido ni en los
  mensajes.
- **Custodia de credenciales.** El token de GitHub vive en el almacén del
  sistema operativo (el Administrador de credenciales de Windows,
  `systemd-creds` en Linux) y se lee dentro del proceso de la herramienta:
  ningún comando lo imprime y el agente nunca lo ve.
- **Máscara de secretos.** Los archivos de configuración, el diff de un pull
  request y el estado de Terraform se muestran con una máscara por lista
  blanca: el agente ve la forma, no los secretos.
- **El circuito.** Pedido, rama de trabajo, commit, push, pull request, CI y un
  merge con controles que solo pasa si el pull request es propio, su head es
  el que se pusheó, el CI está en verde y la rama está al día. Los cambios en
  `.github/`, permisos o infraestructura los mergea una persona.
- **Mutaciones.** Prueban que un test detecta de verdad el cambio que tiene
  que detectar, y restauran el archivo byte a byte.
- **Consumo de tokens.** Lo que consumió cada modelo, por día, proyecto o
  sesión, de las transcripciones locales y sin red.

Todo es Python 3.8+ con la biblioteca estándar: no hay nada que instalar
aparte de git y Python. El CI lo prueba en Linux y en Windows.

## Instalación

Hasta la primera versión en PyPI, desde el repositorio:

```sh
pipx install git+https://github.com/sosajseba/issue-to-merge
# o
uv tool install git+https://github.com/sosajseba/issue-to-merge
```

Quedan dos comandos: `issue-to-merge` y su forma corta, `itm`.

## Para empezar

```sh
itm init mi-trabajo
cd mi-trabajo
itm setup                          # tu identidad de git y tu cuenta de GitHub
itm credentials set github-pat     # en tu propia terminal, nunca desde un agente
itm doctor                         # el estado de todo, sin red
```

`itm init` crea tu **carpeta de trabajo**: el lugar desde donde vos y tus
agentes operan tus repos. Lleva tus reglas locales (`AGENTS.md`), el catálogo
de tus repos, lo que sabés de ellos y un registro de pedidos. Los repos se
clonan adentro, en `repos/`. Las herramientas y las reglas base vienen del
paquete; la carpeta de trabajo es tuya y queda privada.

Las reglas base son lo que sigue tu agente: cómo se trata un pedido (entender,
clasificar, registrar, ejecutar, cerrar), las ramas, qué necesita tu
confirmación antes de actuar hacia afuera, qué controlan los hooks, cómo se
cuidan las credenciales y cómo aprende la carpeta de trabajo de sus errores.
`itm init` las copia a `.itm/rules/` y tu `AGENTS.md` apunta ahí; correlo de
nuevo después de actualizar para traerlas al día. Tus reglas van en
`AGENTS.md`.

Los comandos, los mensajes y la documentación del paquete están en inglés; tus
reglas locales y tu registro pueden ir en el idioma que quieras.

## Hoja de ruta

Primera versión, sin el autopiloto:

1. **Biblioteca base (hecho):** motor de políticas, máscara, almacén de credenciales,
   hooks de git, clientes de git y de GitHub, candados y limpieza.
2. **El circuito (hecho):** rama, commit, push, traer `main`, actualizar,
   auditar, CI, merge, review, issue, comentario, lectura y API.
3. **Extras:** mutaciones, HTTP local, texto de PDFs, estado de Terraform y
   consumo de tokens, medición de carga de páginas (con Playwright), doctor,
   setup y credenciales (hecho).
4. **Reglas base (hecho):** el `AGENTS.md` genérico y los flujos que siguen
   los agentes, en `.itm/rules/` de cada carpeta de trabajo.

Lo próximo: sesiones en paralelo con un entorno local por worktree. El
contrato e `itm instance` están hechos ([docs/instances.es.md](docs/instances.es.md));
`itm test` e `itm verify` también. Después: un autopiloto que lleva los issues
hasta el merge solo.

## Hecho con agentes

Este proyecto se desarrolla con agentes de código, bajo las mismas reglas que
trae. Las contribuciones hechas con agentes son bienvenidas: ver
[CONTRIBUTING](CONTRIBUTING.md) (en inglés).

## Licencia

[MIT](LICENSE) © Juan Sosa
