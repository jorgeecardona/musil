# Grants app: the checked actions are the only write

Use this to make an application change its state only through the actions that `check` explored.

## Run it

```bash
python examples/grants_app/app.py
```

```text
decisions written: 1 of 8
refused: grant: not enabled in 'granted'
```

The second line says `'denied'` when a `deny` process writes first.

## The parts

The model lists the allowed changes:

```python
--8<-- "examples/grants_app/model.py"
```

The store is your database code. `compare_and_set` must be one atomic statement:

```python
--8<-- "examples/grants_app/store.py"
```

The application calls `Machine.apply` and never writes the table:

```python
--8<-- "examples/grants_app/app.py"
```

## Keep other modules from writing

Add this test to your project. It fails when a module other than `store.py` holds SQL that writes
the table. It reads the source text, so it does not find SQL built from parts or writes made
through an ORM.

```python
--8<-- "tests/test_example_grants_app.py"
```

To test the store itself, see `musil.conformance.replay_store` in the [API reference](../api.md).
