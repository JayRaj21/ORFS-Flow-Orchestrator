# report

```
flow-orch report [--flow-dir DIR] --platform P --design D -o report.html
                 [--tag base] [--force] [--fix-dir FIX_WORK_DIR]
```

- The page shows the verdict, what to do, a stage table and the short [`diagnose`](diagnose.md) output.
- What `diagnose --verbose` prints is collapsed under `Full detail`.
- The stage table marks `FIRST FAILURE`, and `GOT MUCH WORSE` if that is a later stage.
- For a setup miss it may show [`CLOCK PERIOD REACHED`](diagnose.md#setup-timing-blocks) for the original run and, with `--fix-dir`, for the best run after the tries.
- It has no script and loads nothing.
- The output name must end in `.html`.
- `--force` replaces an earlier report, never any other file.
- For a page about two runs, see [`compare --html`](compare.md).

`--fix-dir` adds the results of a [`fix --execute`](fix.md) run.

- `fix --execute` writes `fix_result.json` in its `--work-dir` for this.
- The results are judged again from the re-run logs.
- They are left out, with the reason, if the original run or a re-run changed since.
- The verdict at the top is always the original's.

| Exit | Meaning |
| --- | --- |
| 0 | Page written, whatever the verdict |
| 2 | Nothing written: no logs, refused output, unusable `--fix-dir`, or a read or write error |
