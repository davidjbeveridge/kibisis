"""Value-free migration diagnostics; inference metadata remains read-only inventory."""
import warnings

MESSAGE = ('Legacy inference metadata is retained but ignored by capability generation. '
           'Configure models, provider URLs and model authentication in the harness '
           'or a separate operator-owned configuration; no inference values were copied.')


def legacy_warnings(doc):
    if doc.get('defaults') or any(e.get('kind') in ('provider', 'model', 'route')
                                  for e in doc.get('capabilities', {}).values()):
        return [MESSAGE]
    return []


def warn_legacy(doc):
    for message in legacy_warnings(doc):
        warnings.warn(message, UserWarning, stacklevel=2)
