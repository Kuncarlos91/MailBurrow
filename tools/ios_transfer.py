"""Check the narrow CMS envelope emitted by the fictional transfer workflow.

OpenSSL performs all cryptography. This bounded DER reader only enforces the
approved container and algorithms before the decryption step receives a key.
It accepts one RSA-OAEP/SHA-256 recipient, AES-256-GCM with a 12-byte nonce and
16-byte tag, and no optional attributes. It is not a general CMS parser.
"""
import os
import stat
import sys

MAX_PAYLOAD = 512 * 1024 * 1024
MAX_ENVELOPE = MAX_PAYLOAD + 65536
AUTH_ENVELOPED = bytes.fromhex('2a864886f70d0109100117')
DATA = bytes.fromhex('2a864886f70d010701')
RSA_OAEP = bytes.fromhex('2a864886f70d010107')
MGF1 = bytes.fromhex('2a864886f70d010108')
SHA256 = bytes.fromhex('608648016503040201')
AES256_GCM = bytes.fromhex('60864801650304012e')


class Refused(ValueError):
    pass


class Der:
    def __init__(self, handle):
        self.handle = handle

    def node(self, tag, parent):
        head = self.handle.read(2)
        if len(head) != 2 or head[0] != tag:
            raise Refused()
        length = head[1]
        if length & 128:
            count = length & 127
            if not 1 <= count <= 4:
                raise Refused()
            raw = self.handle.read(count)
            if len(raw) != count or raw[0] == 0:
                raise Refused()
            length = int.from_bytes(raw, 'big')
            if length < 128:
                raise Refused()
        end = self.handle.tell() + length
        if end > parent:
            raise Refused()
        return end

    def value(self, tag, parent, maximum=32):
        end = self.node(tag, parent)
        length = end - self.handle.tell()
        if length > maximum:
            raise Refused()
        value = self.handle.read(length)
        if len(value) != length:
            raise Refused()
        return value

    def expect(self, tag, parent, value):
        if self.value(tag, parent) != value:
            raise Refused()

    def skip(self, tag, parent, maximum):
        end = self.node(tag, parent)
        length = end - self.handle.tell()
        if not 1 <= length <= maximum:
            raise Refused()
        self.handle.seek(end)
        return length

    def finish(self, end):
        if self.handle.tell() != end:
            raise Refused()


def _hash_algorithm(reader, parent):
    end = reader.node(0x30, parent)
    reader.expect(6, end, SHA256)
    if reader.handle.tell() < end:
        reader.expect(5, end, b'')
    reader.finish(end)


def verify_envelope(path):
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= MAX_ENVELOPE:
            raise Refused()
        reader = Der(handle)
        outer = reader.node(0x30, info.st_size)
        reader.expect(6, outer, AUTH_ENVELOPED)
        explicit = reader.node(0xa0, outer)
        envelope = reader.node(0x30, explicit)
        reader.expect(2, envelope, b'\0')
        recipients = reader.node(0x31, envelope)
        recipient = reader.node(0x30, recipients)
        reader.expect(2, recipient, b'\0')
        reader.skip(0x30, recipient, 16384)  # IssuerAndSerialNumber
        algorithm = reader.node(0x30, recipient)
        reader.expect(6, algorithm, RSA_OAEP)
        parameters = reader.node(0x30, algorithm)
        hash_parameter = reader.node(0xa0, parameters)
        _hash_algorithm(reader, hash_parameter)
        reader.finish(hash_parameter)
        mask_parameter = reader.node(0xa1, parameters)
        mask_algorithm = reader.node(0x30, mask_parameter)
        reader.expect(6, mask_algorithm, MGF1)
        _hash_algorithm(reader, mask_algorithm)
        for end in (mask_algorithm, mask_parameter, parameters, algorithm):
            reader.finish(end)
        if reader.skip(4, recipient, 1024) < 256:
            raise Refused()
        reader.finish(recipient)
        reader.finish(recipients)
        content = reader.node(0x30, envelope)
        reader.expect(6, content, DATA)
        algorithm = reader.node(0x30, content)
        reader.expect(6, algorithm, AES256_GCM)
        parameters = reader.node(0x30, algorithm)
        if len(reader.value(4, parameters)) != 12:
            raise Refused()
        reader.expect(2, parameters, b'\x10')
        reader.finish(parameters)
        reader.finish(algorithm)
        reader.skip(0x80, content, MAX_PAYLOAD)
        reader.finish(content)
        if len(reader.value(4, envelope)) != 16:
            raise Refused()
        for end in (envelope, explicit, outer, info.st_size):
            reader.finish(end)


def main(args):
    try:
        if len(args) != 2 or args[0] != 'verify-envelope':
            raise Refused()
        verify_envelope(args[1])
    except (OSError, ValueError, OverflowError):
        print('Transfer envelope format refused.')
        return 1
    print('Transfer envelope format accepted.')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
