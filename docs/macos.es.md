# Probar issue-to-merge en una Mac

[Read in English](macos.md)

Una prueba corta, a mano, de que la instalación y el token de GitHub andan en
macOS. Lleva unos diez minutos y no toca nada fuera de una carpeta de prueba y
de un elemento del Llavero, que el último paso borra.

## Qué hace falta

- macOS con las herramientas de línea de comandos: `xcode-select --install`
  trae git y Python 3 (sirve cualquier Python 3.8 o más nuevo).
- [pipx](https://pipx.pypa.io/): `brew install pipx && pipx ensurepath`, o sin
  Homebrew, `python3 -m pip install --user pipx && python3 -m pipx ensurepath`.
  Después, abrí una terminal nueva.
- Un token de GitHub que puedas usar para la prueba. Alcanza con uno
  fine-grained, limitado a un repo tuyo, con Metadata y Contents de solo
  lectura y Pull requests e Issues de lectura y escritura.

## 1. Instalar

```sh
pipx install issue-to-merge
itm --version
```

Muestra la versión (`issue-to-merge 0.1.1` o más nueva).

## 2. Una carpeta de trabajo de prueba

```sh
itm init ~/itm-prueba
cd ~/itm-prueba
itm setup
```

`itm setup` pide tu e-mail y tu nombre de git, tu cuenta de GitHub, cómo habla
git con GitHub y el prefijo del almacén de credenciales, y después pide
confirmar. En el protocolo, contestá `ssh` solo si tu clave SSH ya está
cargada en el agente (`ssh-add -l` la lista); si no, contestá `https`. El
prefijo dejalo como está (`itm`). Solo escribe dentro de `~/itm-prueba`.

## 3. El token en el Llavero

En esta misma terminal (no desde un agente):

```sh
itm credentials set github-pat
```

Pegá el token y apretá Enter. No se ve mientras lo pegás, y va al Llavero de
inicio de sesión sin pasar por la línea de comandos.

```sh
itm credentials check     # [OK] github-pat
itm credentials verify    # [OK] GitHub ... HTTP 200
```

Con `ssh` como protocolo, `verify` además controla con qué cuenta reconoce
GitHub tu clave SSH: un `[FAILED] GitHub SSH` ahí es de la clave, no del
Llavero.

Para verlo donde lo guarda macOS: abrí **Acceso a Llaveros**, elegí el
llavero *inicio de sesión* y buscá `itm:github-pat`. Es una contraseña cuya
cuenta es `github-pat`.

## 4. Algo que hable con GitHub

Con el nombre de un repo tuyo que el token pueda ver:

```sh
itm read <repo> --list
```

Lista los archivos de su rama principal, leídos por la API. Si falla con
"There is no credential store", el paso del Llavero no anduvo: avisanos.

## 5. Limpiar

```sh
itm credentials rm github-pat    # borra el elemento del Llavero
rm -rf ~/itm-prueba
pipx uninstall issue-to-merge    # si no lo querés dejar
```

## Avisar

Si un paso falla, abrí un issue con el paso, el comando y su mensaje (nunca
el token), y `sw_vers -productVersion` y `python3 --version`.
