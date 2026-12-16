# Member 3 • Cultivation and care

Run from the member3 folder in PowerShell. Python 3.10+ and the two packages in requirements.txt are needed. To install missing dependencies use `py -m pip install -r requirements.txt`.

```powershell
py script.py --min_plants 10000
```

For a small first batch use `py script.py --min_plants 10 --verbose`. This is a real batch and consumes those matches. For offline tests use `py -m unittest -v`. Run only one copy at a time.

## Speed and recovery

The default scheduler overlaps all six sites on different plants. It keeps one lookup at a time per source and one request at a time per destination host, including redirects. Each plant still moves through the priority order below. A later source only runs if earlier evidence leaves fewer than 15 fields. Use `--serial` to process one site at a time.

The progress bar counts plants that reached 15 fields or exhausted the remaining sources. Source messages can interleave. Per-source coverage is shown in priority order at the end of each batch. Elapsed time includes any waits and retries.

For an existing laptop installation, stop the old process with Ctrl+C and wait for the PowerShell prompt. Replace script.py and sources.py together. Keep the existing output directory and list.txt. Repeat the original command. Lookups already committed to SQLite are reused. An interruption can leave at most one uncommitted lookup per source. Active HTTP calls may need time to finish before the process exits.

## Selection

The script reads ../list.txt in order. It reads RHS sitemap metadata for numeric profile URLs and keeps only matching slugs. It requests individual profiles for listed names and verifies headings. An exact RHS profile counts toward the batch even when its care data is sparse. Missing pages, cultivars, and identified synonym entries do not count. Exact matching may miss alternative names. No other species are added.

The target is new RHS matches across the entire run. By default, every 100 matches go through all remaining stages before the next 100 start. There is no time limit. Repeat the command to resume an interrupted run, including its original target. The optional --batch_size flag changes the group size. It cannot guarantee that many qualifying plants. If RHS runs out the batch is smaller. A fresh run skips previously saved plants and all previously completed candidates, including those below 15. Plants with no RHS match do not enter later stages.

1. RHS provides the initial profiles.
2. NC State Plant Toolbox supplements records below 15. Qualifying records are exported at this point, or earlier if the whole first stage qualifies.
3. Oregon State Landscape Plants supplies guidance for woody species.
4. Gardeners' World supplies growing advice and planting conditions.
5. PFAF supplements the remaining gaps.
6. Plant Care Book supplies seasonal care guidance for temperate Northern Hemisphere conditions. Review local applicability.

Previously saved Floraisia evidence is retained. No new requests go to that site. Secondary connection failures skip the source for that batch after retries. A larger explicit --min_plants value extends a paused run, including the unfinished batch.

Per-source totals count only new fields. Combined totals count distinct fields for the current batch. Thresholds overlap. Each page is requested as a whole, with extraction restricted to gaps. First available evidence wins. Field IDs and names are in profiles.py. Values are original text or extracted phrases. Review samples before merging, especially prose, conditional instructions and measurements. Missing values are null.

## Upgrade earlier batches

Run `py enrich.py --verbose` to reuse completed batches and retry previously missed NC State profiles once, then fill gaps from Oregon State, Gardeners' World and Plant Care Book. Existing 15+ records are skipped. No new RHS names are selected. Run `py enrich.py --export-only` for offline export. Finish an interrupted script.py batch before running enrich.py.

## Files and recovery

- output/run.log records terminal progress automatically.
- Keep the entire member3 folder next to list.txt when moving to another computer. Stop the old process first and use only one copy. No raw archives are needed.

- output/plants.jsonl holds one record per qualifying scientific name, including all 20 keys, source links, field evidence and UTC timestamps. It is read on startup and updated by atomic replacement.
- output/plants_10_14.jsonl holds records with 10 through 14 distinct fields. They move to plants.jsonl upon reaching 15.
- output/progress.sqlite3 stores the URL index, per-lookup results, incomplete plants, finished names and active batch. Keep both files together. Do not edit the input during a batch.
- Ctrl+C pauses. Repeat the command to resume the active target even if a different size is passed. A lookup interrupted before commit may be repeated.
- Use --every 5 to log every fifth lookup, or --verbose for every plant. Default delay is 2 seconds per host plus request time. A large batch may take more than a day.
- --refresh-index reloads RHS routing metadata before a new batch. --retry-misses clears nonmatches before a batch or while still selecting names. It preserves a locked cohort.
- Access restrictions skip the affected secondary source. RHS restrictions and exhausted RHS retries pause the job. Rate-limited secondary sources are skipped for the rest of the session. Respect the source's wait intervals and check permissions for bulk use and redistribution. Verify the page format if match rates drop unexpectedly.

## Overnight mode

Run `py script.py --min_plants 10000 --overnight`. A failing secondary lookup disables that source for the remaining batches after built-in retries. Normal missing profiles do not disable a site. Disabled sources are remembered in SQLite when resuming with --overnight and reset after completion. This can reduce coverage during a broad network outage.

RHS is required. Temporary connection errors and rate limits cause a wait and automatic retry with increasing delays from one to fifteen minutes, respecting longer Retry-After values. Permanent RHS access restrictions and storage failures still stop the run. Ctrl+C pauses it. Repeat the same command after closing the terminal or restarting Windows. No time limit or background service is installed.
