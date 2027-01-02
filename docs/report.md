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
- Folder paths are replaced or cut short, so that the page can be shared. See [below](#paths-in-the-page).
- The output name must end in `.html`.
- `--force` replaces an earlier report, never any other file.
- For a page about two runs, see [`compare --html`](compare.md).

`--fix-dir` adds the results of a [`fix --execute`](fix.md) run.

- `fix --execute` writes `fix_result.json` in its `--work-dir` for this.
- A [`--confirm-period`](fix.md#running-the-suggested-period) run is shown after `BEST:` with its verdict, and `What to do` says whether the slower clock was met.
- The results are judged again from the re-run logs.
- They are left out, with the reason, if the original run or a re-run changed since.
- The verdict at the top is always the original's.

## Paths in the page

A path can hold your user name and shows how your folders are laid out, so these are changed in all the page's text,
including quoted log lines and the `fix` command. Terminal output is not changed.

| In the page | Instead of |
| --- | --- |
| `FLOW_DIR` | the `--flow-dir` directory |
| `FIX_DIR` | the `--fix-dir` directory |
| `…/NAME` | a path in your home directory, or in any other `/home/NAME` or `/Users/NAME`: only its last name |
| `~` | such a home directory itself |

- A directory is replaced as given, as an absolute path and with symlinks resolved. A name with no `/`, such as
  `flow`, is left as it is.
- A line number after the path stays: `…/constraint.sdc:12`.
- A path under `FLOW_DIR` or `FIX_DIR` keeps what follows it.
- A last name that is the user name is left out too, and only `…` is shown.
- Put your directory back in place of `FLOW_DIR`, and the full path in place of any `…/NAME`, before running the
  `fix` command.
- The footer says when the page was made, not from where.
- Paths inside the image, under `/OpenROAD-flow-scripts`, are left, and so are `/work` paths unless they are under a
  directory in the table.
- Another user's home joined to a name before it, such as `core/home/q`, is taken for a net name and left. Your
  home, `FLOW_DIR` and `FIX_DIR` are replaced there too, unless the directory has only one name, such as `/flow`.
- A relative directory such as `core/alu` is replaced only where it stands alone or leads to `logs`, `reports`,
  `results`, `objects`, `designs` or a name with a `.` in it.
- A path is cut short only up to a space, `,`, `;`, `=` or `|`. In a home, `/home/ann/My Designs/top/a.sdc` becomes
  `…/My Designs/top/a.sdc`, so the folders after that point still show.
- A home path joined by `&`, `+`, `#`, `{` or `\n` to a path inside the Docker image (`/OpenROAD-flow-scripts/...`) is read as
  part of it and left as it is.
- In another machine's home, a user name with a space is only partly replaced: `/home/Ann Lee/x` becomes `~ Lee/x`.
- Another user's home under a directory with a space, such as `/mnt/My Disk/home/bob/x`, is taken for a net name
  and left, user name included.
- Any other path a log quotes is left too, for example a mounted design under `/mnt` or `/tmp`. So are design,
  platform, tag, net, cell and file names, and the rest of the log text. Read the page before you share it.

## Exit codes

| Exit | Meaning |
| --- | --- |
| 0 | Page written, whatever the verdict |
| 2 | Nothing written: no logs, refused output, unusable `--fix-dir`, or a read or write error |
