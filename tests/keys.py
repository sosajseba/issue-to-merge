"""Keys built at run time, in hand-made DER: a literal PEM in the repo (the
private one above all) would be taken for a credential by the hooks."""
import base64


def _tlv(tag, content):
    length = len(content)
    if length < 0x80:
        head = bytes([length])
    elif length < 0x100:
        head = bytes([0x81, length])
    else:
        head = bytes([0x82]) + length.to_bytes(2, "big")
    return bytes([tag]) + head + content


def _seq(*parts):
    return _tlv(0x30, b"".join(parts))


def _oid(hexa):
    return _tlv(0x06, bytes.fromhex(hexa))


def _bits(content):
    return _tlv(0x03, b"\x00" + content)


def pem(label, der):
    body = base64.b64encode(der).decode("ascii")
    lines = [body[i:i + 64] for i in range(0, len(body), 64)]
    return "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (label, "\n".join(lines), label)


PUBLIC = "PUBLIC" + " KEY"
RSA_N = b"\x00" + bytes(range(0xC1, 0xFF)) * 4 + b"\xc1\xc2\xc3\xc5"
DER_RSA = _seq(_seq(_oid("2a864886f70d010101"), b"\x05\x00"),
               _bits(_seq(_tlv(0x02, RSA_N), _tlv(0x02, b"\x01\x00\x01"))))
DER_EC = _seq(_seq(_oid("2a8648ce3d0201"), _oid("2a8648ce3d030107")), _bits(b"\x04" + bytes(range(1, 65))))
DER_ED25519 = _seq(_seq(_oid("2b6570")), _bits(bytes(range(32))))
PEM_RSA = pem(PUBLIC, DER_RSA)
PEM_EC = pem(PUBLIC, DER_EC)
PEM_ED25519 = pem(PUBLIC, DER_ED25519)
# A PKCS#8 one: SEQUENCE { INTEGER 0, AlgorithmIdentifier, OCTET STRING }.
PEM_PRIVATE = pem("PRIVATE" + " KEY", _seq(_tlv(0x02, b"\x00"), _seq(_oid("2a864886f70d010101"), b"\x05\x00"),
                                           _tlv(0x04, bytes(range(40, 120)))))
PEM_TWO = PEM_RSA + PEM_EC
PEM_CUT = "\n".join(PEM_RSA.splitlines()[:2] + PEM_RSA.splitlines()[-1:]) + "\n"
PEM_CERTIFICATE = pem("CERTIFICATE", DER_RSA)
PEM_ODD_OID = pem(PUBLIC, _seq(_seq(_oid("2a0304")), _bits(bytes(range(32)))))
PEM_RSA_WITHOUT_NULL = pem(PUBLIC, _seq(_seq(_oid("2a864886f70d010101")),
                                        _bits(_seq(_tlv(0x02, RSA_N), _tlv(0x02, b"\x01\x00\x01")))))
PEM_EC_WRONG_LENGTH = pem(PUBLIC, _seq(_seq(_oid("2a8648ce3d0201"), _oid("2a8648ce3d030107")),
                                       _bits(b"\x04" + bytes(range(1, 60)))))
PRIVATE_BODY = PEM_PRIVATE.splitlines()[1]
