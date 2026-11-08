"""`texts.NAME` is replies.NAME in the language of the conversation being handled: replies_pt.NAME for clients who
write in Portuguese. The code that decides uses it instead of replies directly, so it never has to ask which language."""
from ..core.language import language
from . import replies, replies_pt


class _Texts:
    def __getattr__(self, name: str):
        return getattr(replies_pt if language() == "pt" else replies, name)


texts = _Texts()
