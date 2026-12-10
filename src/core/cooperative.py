"""Cooperative checkpoints in long pure-data projections."""

def checked_iter(values, checkpoint=None, *, every=128):
    if checkpoint is None:
        yield from values
        return
    for index, value in enumerate(values):
        if index % every == 0:
            checkpoint()
        yield value
    checkpoint()
