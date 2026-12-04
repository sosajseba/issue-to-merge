"""Allow-list masking of configuration files.

Used by `itm show-config` (and, later, by the commands that read a repo
without cloning it and that read Terraform state). Keys and structure are
shown; of the values, only what is clearly harmless: booleans, short numbers,
hosts, URLs without credentials or query, and plain words. Everything else is
replaced by its length and its shape. Of a connection string, only the server
and the database are shown.

An allow-list on purpose: a heuristic that looks for "what seems secret"
fails open, because what it does not recognize it shows.

A versioned template (`.env.example`, `*.sample`, `*.template`) is
documentation of the repo: its comments are shown as they are. A comment that
is a commented-out variable (`# KEY=value`) is shown with its value masked,
like any value: that is where a secret copied by mistake can hide.

A public key (a single PEM `PUBLIC KEY` block whose DER is a well-formed
SubjectPublicKeyInfo of a known algorithm) is shown in Terraform outputs: it
is public. Anything else that starts with `-----BEGIN` (a private key, a
certificate, a PEM with something else attached or that does not parse)
stays hidden.
"""
import base64
import binascii
import json
import re

from .base import ItmError

HEADER = ("# Masked by allow-list: only booleans, numbers, hosts, URLs without"
          " credentials and plain words. Everything else, its length and shape.")

SAFE_LITERALS = {"true", "false", "null", "none", "yes", "no", "on", "off", "~", ""}
NUMBER = re.compile(r"^-?\d{1,10}(\.\d{1,6})?$")
HOST = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}\.)+[a-z]{2,24}(:\d{1,5})?$")
LOCAL_HOST = re.compile(r"^(localhost|[a-z0-9-]+(\.[a-z0-9-]+)*\.(svc|local|internal)(\.cluster\.local)?)(:\d{1,5})?$")
WORD = re.compile(r"^[A-Za-z][a-z]{0,23}$")
PATH_SEGMENT = re.compile(r"^[a-z0-9._~-]{0,40}$")
URL = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]{1,10})://(?P<rest>[^\s]*)$", re.IGNORECASE)
CONN_KEYS_SHOWN = {"server", "data source", "host", "address", "addr", "network address",
                   "database", "initial catalog"}


def shape(value):
    """A value as its length and the kinds of characters it has."""
    kinds = []
    if re.search(r"[a-z]", value):
        kinds.append("lowercase")
    if re.search(r"[A-Z]", value):
        kinds.append("uppercase")
    if re.search(r"\d", value):
        kinds.append("digits")
    if re.search(r"[^A-Za-z0-9]", value):
        kinds.append("symbols")
    return "<hidden: %d characters, %s>" % (len(value), "+".join(kinds) or "empty")


def safe_url(value):
    m = URL.match(value)
    if not m:
        return None
    rest = m.group("rest")
    if "@" in rest.split("/", 1)[0]:
        return None
    hostport, _, path = rest.partition("/")
    path, _, query = path.partition("?")
    if not (HOST.match(hostport.lower()) or LOCAL_HOST.match(hostport.lower())):
        return None
    if not all(PATH_SEGMENT.match(seg) for seg in path.split("/")):
        return None
    shown = "%s://%s/%s" % (m.group("scheme"), hostport, path)
    if query:
        shown += "?" + shape(query)
    return shown


def connection_string(value):
    parts = [p for p in value.split(";") if p.strip()]
    pairs = [p.split("=", 1) for p in parts if "=" in p]
    if len(pairs) < 2 or not any(k.strip().lower() in CONN_KEYS_SHOWN for k, _ in pairs):
        return None
    shown, hidden = [], 0
    for key, val in pairs:
        if key.strip().lower() in CONN_KEYS_SHOWN and (HOST.match(val.strip().lower()) or WORD.match(val.strip())
                                                       or re.match(r"^[A-Za-z0-9._,\\-]{1,64}$", val.strip())):
            shown.append("%s=%s" % (key.strip(), val.strip()))
        else:
            hidden += 1
    return ";".join(shown) + ";<%d field(s) hidden>" % hidden


def mask_scalar(raw):
    value = raw.strip()
    quote = ""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        quote, value = value[0], value[1:-1]
    low = value.lower()
    if low in SAFE_LITERALS or NUMBER.match(value) or WORD.match(value):
        shown = value
    elif HOST.match(low) or LOCAL_HOST.match(low):
        shown = value
    else:
        shown = safe_url(value) or connection_string(value) or shape(value)
    return quote + shown + quote


JSON_PAIR = re.compile(r'^(\s*"(?P<key>[^"]*)"\s*:\s*)("(?:[^"\\]|\\.)*"|[^,{}\[\]\s][^,{}\]]*?)(\s*,?\s*)$')
YAML_PAIR = re.compile(r"^(\s*(?:-\s+)?(?P<key>[^\s:#\"'][^:#]*?):[ \t]+)(.+?)(\s+#.*)?$")
YAML_ITEM = re.compile(r"^(\s*-\s+)(.+?)(\s+#.*)?$")
ENV_PAIR = re.compile(r"^(\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_.:-]*)\s*=\s*)(.*)$")
STRUCTURE = re.compile(r'^\s*([{}\[\],]*|[^:#=\s"\']+:\s*[|>]?[-+]?|"[^"]*"\s*:\s*[{\[]|-)\s*$')
COMMENT = re.compile(r"^(\s*)(#|//)(.*)$")
PLAIN_TEXT = re.compile(r"^[A-Za-z .,;:()'\"-]*$")

# Keys whose value is structure (a variable name, a resource type, an image)
# and not data: shown when the value looks like an identifier.
STRUCTURAL_KEYS = {"name", "kind", "apiversion", "type", "namespace", "image", "repository",
                   "chart", "version", "tag", "path", "environment"}
IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:/@-]{1,80}$")


def mask_comment(text):
    return text if PLAIN_TEXT.match(text) else " " + shape(text.strip())


TEMPLATE = re.compile(r"\.(example|sample|template)$", re.IGNORECASE)
COMMENTED_ENV = re.compile(r"^(\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_.:-]*\s*=\s*)(.*)$")


def is_template(path):
    """A versioned template (.env.example, *.sample, *.template): its comments
    are documentation of the repo."""
    return bool(TEMPLATE.search(str(path)))


def mask_line(line, template=False):
    m = COMMENT.match(line)
    if m:
        if template:
            variable = COMMENTED_ENV.match(m.group(3))
            if variable:
                return m.group(1) + m.group(2) + variable.group(1) + mask_scalar(variable.group(2))
            return line
        return m.group(1) + m.group(2) + mask_comment(m.group(3))
    if STRUCTURE.match(line):
        return line
    for pattern in (JSON_PAIR, YAML_PAIR, ENV_PAIR, YAML_ITEM):
        m = pattern.match(line)
        if not m:
            continue
        keyed = "key" in pattern.groupindex
        prefix, value = m.group(1), m.group(3 if keyed else 2)
        rest = m.groups()[-1] if len(m.groups()) > (3 if keyed else 2) else ""
        rest = rest or ""
        if value.strip() in ("{", "[", "|", ">", "|-", ">-", "{}", "[]"):
            return line
        if value.strip().startswith(("{", "[")):
            return prefix + shape(value.strip())
        if rest.strip().startswith("#"):
            rest = " #" + mask_comment(rest.strip()[1:])
        key = (m.groupdict().get("key") or "").strip().lower()
        bare = value.strip().strip("\"'")
        if key in STRUCTURAL_KEYS and IDENTIFIER.match(bare):
            return prefix + value.strip() + rest
        return prefix + mask_scalar(value) + rest
    indent = re.match(r"^\s*", line).group(0)
    return indent + shape(line.strip())


def mask_text(text, template=False):
    """The lines of a configuration file, masked. The raw text stays in
    memory: it is never written anywhere."""
    return [mask_line(line, template) for line in text.splitlines()]


def mask_bytes(data, template=False):
    return mask_text(data.decode("utf-8-sig", errors="replace"), template)


# --- Terraform: the output of "terraform state show" (HCL) and of
# "terraform output -json". The state has in clear what the provider does not
# mark as sensitive (a custom header of a CDN origin, for instance): it is
# masked like any value.

TF_ADDRESS = re.compile(r'^\s*# [A-Za-z0-9_.\-\[\]"]+:\s*$')
TF_BLOCK = re.compile(r'^\s*((resource|data)\s+"[\w-]+"\s+"[\w-]+"|[A-Za-z_][\w-]*)\s*\{\s*$')
TF_CLOSE = re.compile(r"^\s*([}\])]*,?|EOT)\s*$")
TF_PAIR = re.compile(r'^(\s*(?:"(?P<qkey>[^"]*)"|(?P<key>[A-Za-z_][\w-]*))\s*=\s*)(?P<value>.*?)(?P<comma>,?)\s*$')
TF_ITEM = re.compile(r'^(\s*)(?P<value>"(?:[^"\\]|\\.)*"|[^\s,"]+)(?P<comma>,?)\s*$')
TF_HARMLESS = {"{", "[", "{}", "[]", "(", "(sensitive value)", "(sensitive)", "null", "<<-EOT", "<<EOT"}
# Keys whose value is an option from a closed list (https-only, TLSv1.2_2021,
# PriceClass_100): shown when it looks like an identifier.
TF_OPTION = re.compile(r"(^|_)(protocol|protocols|policy|class|type|mode|status|region|version|method|methods|"
                       r"engine|runtime|architecture|tier|format|algorithm)$")
TF_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")


def _tf_key(m):
    return (m.group("key") or m.group("qkey") or "").lower()


def mask_terraform_line(line, option_list=False):
    """One line of "terraform state show". `option_list` says the line is
    inside the list of an option key (origin_ssl_protocols = [ ... ]): its
    items that look like an identifier are shown."""
    if TF_ADDRESS.match(line) or TF_BLOCK.match(line) or TF_CLOSE.match(line):
        return line
    m = TF_PAIR.match(line)
    if m:
        value = m.group("value").strip()
        key = _tf_key(m)
        bare = value.strip('"')
        if value in TF_HARMLESS:
            shown = value
        elif key in STRUCTURAL_KEYS and IDENTIFIER.match(bare):
            shown = value
        elif TF_OPTION.search(key) and TF_IDENTIFIER.match(bare):
            shown = value
        elif value.startswith(("[", "{")):
            shown = shape(value)
        else:
            shown = mask_scalar(value)
        return m.group(1) + shown + m.group("comma")
    m = TF_ITEM.match(line)
    if m:
        value = m.group("value")
        if option_list and TF_IDENTIFIER.match(value.strip('"')):
            return line.rstrip()
        return m.group(1) + mask_scalar(value) + m.group("comma")
    return mask_line(line)


def mask_terraform(text):
    """The lines of "terraform state show", masked: the address of the
    resource, the blocks, the keys and the harmless values are shown. The raw
    text stays in memory: it is never written anywhere."""
    lines, options = [], False
    for line in text.splitlines():
        lines.append(mask_terraform_line(line, options))
        m = TF_PAIR.match(line)
        if m and m.group("value").strip() == "[":
            options = bool(TF_OPTION.search(_tf_key(m)))
        elif re.match(r"^\s*\]", line):
            options = False
    return lines


LONG_TOKEN = re.compile(r"^(?=.*[A-Za-z])(?=.*\d).{12,}$")


def mask_prose(line):
    """A message (the error of a command): the words are shown; a long token
    with letters and digits, which can be a value, comes out as its shape."""
    return re.sub(r"\S+", lambda m: shape(m.group(0)) if LONG_TOKEN.match(m.group(0)) else m.group(0), line)


# --- Public keys: the only PEM that is shown. The check fails closed:
# anything that is not exactly a SubjectPublicKeyInfo of a known algorithm,
# with the exact lengths, is not a public key.

PEM_BEGIN = "-----BEGIN PUBLIC KEY-----"
PEM_END = "-----END PUBLIC KEY-----"
PEM_LINE = re.compile(r"^[A-Za-z0-9+/]{1,76}={0,2}$")
PEM_MAX = 4096  # characters: a 4096-bit RSA key takes about 800

OID_RSA = bytes.fromhex("2a864886f70d010101")
OID_EC = bytes.fromhex("2a8648ce3d0201")
# Curve -> length of the uncompressed point (0x04 || X || Y).
EC_CURVES = {
    bytes.fromhex("2a8648ce3d030107"): 65,   # P-256
    bytes.fromhex("2b81040022"): 97,         # P-384
    bytes.fromhex("2b81040023"): 133,        # P-521
    bytes.fromhex("2b8104000a"): 65,         # secp256k1
}
# Edwards and Montgomery: no parameters, a key of fixed length.
OID_NO_PARAMETERS = {
    bytes.fromhex("2b6570"): 32,  # Ed25519
    bytes.fromhex("2b6571"): 57,  # Ed448
    bytes.fromhex("2b656e"): 32,  # X25519
    bytes.fromhex("2b656f"): 56,  # X448
}


def _der(data, pos):
    """A DER element at pos: (tag, start of the content, end). Only definite
    lengths in their minimal form; None if it does not close."""
    if pos + 2 > len(data):
        return None
    tag, length = data[pos], data[pos + 1]
    pos += 2
    if length & 0x80:
        length_bytes = length & 0x7F
        if length_bytes not in (1, 2) or pos + length_bytes > len(data):
            return None
        length = int.from_bytes(data[pos:pos + length_bytes], "big")
        if length < 0x80 or (length_bytes == 2 and length < 0x100):
            return None
        pos += length_bytes
    end = pos + length
    if end > len(data):
        return None
    return tag, pos, end


def _sequence(data, start, end):
    """The elements of a SEQUENCE, which must fill it entirely."""
    elements, pos = [], start
    while pos < end:
        element = _der(data[:end], pos)
        if not element:
            return None
        elements.append(element)
        pos = element[2]
    return elements


def _rsa_integer(data, element):
    tag, start, end = element
    return tag == 0x02 and end > start and data[start] < 0x80


def _spki(der):
    root = _der(der, 0)
    if not root or root[0] != 0x30 or root[2] != len(der):
        return False
    parts = _sequence(der, root[1], root[2])
    if not parts or len(parts) != 2 or parts[0][0] != 0x30 or parts[1][0] != 0x03:
        return False
    algorithm = _sequence(der, parts[0][1], parts[0][2])
    if not algorithm or algorithm[0][0] != 0x06:
        return False
    oid = der[algorithm[0][1]:algorithm[0][2]]
    parameters = algorithm[1:]
    _, start, end = parts[1]
    if end - start < 2 or der[start] != 0:
        return False
    key = der[start + 1:end]
    if oid == OID_RSA:
        if len(parameters) != 1 or parameters[0][0] != 0x05 or parameters[0][1] != parameters[0][2]:
            return False
        rsa = _der(key, 0)
        if not rsa or rsa[0] != 0x30 or rsa[2] != len(key):
            return False
        numbers = _sequence(key, rsa[1], rsa[2])
        return bool(numbers) and len(numbers) == 2 and all(_rsa_integer(key, n) for n in numbers) \
            and numbers[0][2] - numbers[0][1] >= 64
    if oid == OID_EC:
        if len(parameters) != 1 or parameters[0][0] != 0x06:
            return False
        length = EC_CURVES.get(der[parameters[0][1]:parameters[0][2]])
        return length is not None and len(key) == length and key[0] == 0x04
    if oid in OID_NO_PARAMETERS:
        return not parameters and len(key) == OID_NO_PARAMETERS[oid]
    return False


def is_public_key(value):
    """True only if value is a single PEM PUBLIC KEY block (with whitespace
    around it, nothing else) whose DER is a well-formed SubjectPublicKeyInfo
    of RSA, EC or Edwards."""
    if not isinstance(value, str) or len(value) > PEM_MAX:
        return False
    lines = value.strip().replace("\r\n", "\n").split("\n")
    if len(lines) < 3 or lines[0] != PEM_BEGIN or lines[-1] != PEM_END:
        return False
    body = lines[1:-1]
    if not all(PEM_LINE.match(line) for line in body):
        return False
    if any("=" in line for line in body[:-1]):
        return False
    try:
        der = base64.b64decode("".join(body), validate=True)
    except (binascii.Error, ValueError):
        return False
    return _spki(der)


def mask_outputs(text):
    """The lines of "terraform output -json", masked like any JSON, except a
    value that is a public key, which is shown whole."""
    lines = []
    for line in text.splitlines():
        m = JSON_PAIR.match(line)
        if m and m.group(3).startswith('"'):
            try:
                value = json.loads(m.group(3))
            except ValueError:
                value = None
            if is_public_key(value):
                lines.append(line)
                continue
        lines.append(mask_line(line))
    return lines


def public_key_from_outputs(text, name):
    """The PEM of the output `name` of "terraform output -json", if it is a
    public key. Otherwise an ItmError that does not show the value."""
    try:
        outputs = json.loads(text)
    except ValueError:
        raise ItmError("terraform output -json did not return JSON.")
    output = outputs.get(name) if isinstance(outputs, dict) else None
    if not isinstance(output, dict) or "value" not in output:
        raise ItmError("There is no output %s in the root module." % name)
    value = output["value"]
    if not is_public_key(value):
        raise ItmError("The output %s is not a public key (a single valid PEM PUBLIC KEY block): "
                       "it is not written." % name)
    return value.strip() + "\n"
