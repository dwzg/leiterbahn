# Electronics as classes, a trial

Not part of the library. It tests the proposal in [docs/language.md](../../docs/language.md) on a real board.

| File | |
|---|---|
| `blocks.py` | The core: quantities with units, ports, `Block`, `Part`, and what is made from a finished tree |
| `parts.py` | Parts: what they stand and how they behave |
| `circuits.py` | Circuits that know of no board: converter, coil driver, line sense, ... |
| `probe_wink.py` | The board of `examples/probe-wink`, from those |

```
cd experiments/blocks
PYTHONPATH=../../src python same.py     # the same parts, nets and rules as the example? does its layout pass?
PYTHONPATH=../../src python trial.py    # numbers and simulation, then with mistakes (needs ngspice)
```

The models in `parts.py` are simple ones of our own, not the makers'. Some values in them are guesses, and say so.
