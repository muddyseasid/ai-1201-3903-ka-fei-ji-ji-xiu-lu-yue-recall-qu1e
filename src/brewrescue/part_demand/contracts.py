from dataclasses import dataclass

from ..model import ContractError, fingerprint, identifier, integer, mapping, strings, text


@dataclass(frozen=True)
class PartDemand:
    """改口后的换件需求：必换件、允许的替代件与适配机型。

    ``required`` 是改口后的必换件（如阀芯），``substitutes`` 是允许代替的合格件
    （如密封圈）。只要一种合格件到场即可，任一合格件都足以进入候补。
    """

    id: str
    revision: int
    required: str
    substitutes: tuple = ()
    fit: str = ''

    @classmethod
    def load(cls, raw):
        body = mapping(raw, 'demand')
        required = text(body.get('required'), 'required part', 72)
        substitutes = strings(body.get('substitutes', []), 'substitute parts', 8)
        if required in substitutes:
            raise ContractError('substitutes', 'REQUIRED_IN_SUBSTITUTES')
        fit = text(body['fit'], 'fit reference', 72) if body.get('fit') is not None else ''
        return cls(identifier(body.get('id'), 'demand id'),
                   integer(body.get('revision', 1), 'demand revision', 1),
                   required, substitutes, fit)

    def digest(self):
        return fingerprint({'id': self.id, 'revision': self.revision, 'required': self.required,
                            'substitutes': list(self.substitutes), 'fit': self.fit})


@dataclass(frozen=True)
class WaitlistRef:
    """候补令牌：签发时的需求摘要、条目标识、修订与合格类型。"""

    demand: str
    key: str
    revision: int
    kind: str

    def token(self):
        return f'{self.demand}|{self.key}|{self.revision}|{self.kind}'

    @classmethod
    def parse(cls, value):
        parts = value.split('|')
        if len(parts) != 4:
            raise ContractError('waitlist', 'MALFORMED_WAITLIST')
        digest, key, revision, kind = parts
        if len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest):
            raise ContractError('waitlist', 'MALFORMED_WAITLIST')
        if kind not in ('exact', 'substitute'):
            raise ContractError('waitlist', 'MALFORMED_WAITLIST')
        if not revision.isdecimal() or int(revision) < 1:
            raise ContractError('waitlist', 'MALFORMED_WAITLIST')
        return cls(digest, identifier(key, 'waitlist key'), int(revision), kind)
