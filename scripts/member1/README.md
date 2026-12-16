# Member 1 | Identity, distribution, images and plant health

Run in PowerShell inside member1 with Python 3.10 or later. This project uses the existing list.txt and the archives under ../data/raw. No API key is needed. Leave the other team folders alone.

    py -m pip install -r requirements.txt
    py script.py --min_plants 100 --batch_size 25 --overnight
    py stats.py

The target counts new scientific names checked in list order. The number qualifying depends on coverage. On resume and after each completed batch, the script rebuilds three files from output/progress.sqlite3. Use py script.py --export-only to rebuild them offline.

* output/allplants.jsonl contains every species with 10 or more fields.
* output/plants_10_14.jsonl contains species with 10 through 14 fields.
* output/plants.jsonl contains species with 15 through 20 fields.

Use the combined file alone or the two disjoint files together. Each row contains all 20 keys, scientific_name, field_count and evidence in sources. Missing fields are null. Each field counts once regardless of list length. Scores below 10 remain in the checkpoint.

After a temporary rate limit, the client honors Retry-After and increases the interval on that host. Every ten consecutive successful HTTP 200 responses halve the extra interval down to the configured minimum, subject to the site's crawl rules.

## Running and recovery

    py script.py --target 10000 --overnight

This sets an absolute total of 10,000 checked names including earlier batches. It can extend a paused run. Repeating the command after reaching the target adds no new names. The target does not guarantee 10,000 qualifying records.

New and resumed runs reuse country codes from georeferenced GBIF observations returned by grouped image searches when the species key matches exactly. These samples can miss countries. A missing sample triggers an individual lookup. Run py script.py --repair --overnight separately to request full country lists for sampled species and previously skipped lookups. Image attribution and name checks remain active.

Wikipedia runs alongside grouped GBIF requests. Each site has one worker. Normal collection appends new rows after each batch. Startup, repair and --export-only rebuild all exports from SQLite, including after an interruption. Keep output/progress.sqlite3.

* The first run reuses catalog.sqlite3 or builds it from gbif_simple.txt.gz, wcvp.zip and inat_taxonomy.dwca.zip. Run py catalog.py to rebuild if the archives change. Keep the master list unchanged for the duration of a run.
* The first online run tries to download the 56.5 MB EPPO snapshot, checks SHA-256, and caches parsed matches in eppo-index.json. This one-time operation can take several minutes. GBIF and Wikipedia then run independently with one worker per site and a two-second delay by default. The optional PLANT_CONTACT environment variable identifies your project to remote services in its User-Agent.
* Use py script.py --min_plants 500 --overnight for a fresh 500-name run. If 100 have already completed, use 400 to reach 500. The default batch size is 100. Use --verbose or --every 5 to increase logging.
* One process per output folder. After an interruption repeat the command. SQLite preserves completed requests and the original goal. A request interrupted before commit may repeat. Windows restarts require a manual relaunch.
* Check output/run.log for access restrictions, failures and match counts. Overnight mode skips a failed service for the current run. If both online workers are unavailable the job pauses. Respect server wait intervals before retrying. Use --retry-sources when resuming to enable skipped services again.
* py script.py --repair --overnight revisits skipped requests without advancing through the list. Existing evidence is retained. Completed lookups with no match remain cached. Repair has its own checkpoint and can run while normal collection is paused. Never start both processes simultaneously. HTTP 429 responses are retried twice with backoff and Retry-After support.
* py script.py --export-only regenerates the JSONL from completed records. py stats.py reports field coverage, score distribution and source contributions. py script.py --offline --min_plants 500 checks only local taxonomy, names and distribution without advancing any run. py -m unittest -v runs isolated tests.

## Evidence and limits

The team assignment lists 60 IDs for members 2–4. This folder covers the remaining IDs from lista_info.md. The project uses the exact binomial as the join key.

* [GBIF Backbone](https://www.gbif.org/dataset/d7dddbf4-2cf0-4f39-9b2a-bb099caae36c) supplies accepted identifiers, classification and species synonyms. [Kew WCVP](https://sftp.kew.org/pub/data-repositories/WCVP/) adds accepted species, synonyms and documented native or introduced areas, excluding doubtful and extinct records. [iNaturalist](https://www.inaturalist.org/) supplies English and Romanian names from its taxonomy archive. Archive timestamps indicate when data was indexed. Their release dates may be earlier.
* [GBIF](https://techdocs.gbif.org/en/openapi/) supplies vernacular names and observed countries, using georeferenced human observations marked present and filtered for geospatial issues. These country codes do not indicate nativity. Photo searches run in groups by species key, with individual fallback for missed species. Only PRESENT or DETECTED observations matching the species key can supply images. Field 33 contains links, creator credit, license and occurrence links for up to three photographs with explicit CC0, CC BY or CC BY-SA metadata. No binaries are copied. Verify rights, identification and attribution before publication.
* [EPPO snapshot on Zenodo](https://doi.org/10.5281/zenodo.23047175) supplies host associations. Experimental and doubtful records are excluded. For fields 69–73, an EPPO object records the associated taxon and code. Its taxonomic group is checked using the archive lineage or an exact GBIF match. This indicates a documented host association, not a diagnosis, a claim about local prevalence or a specific disease name. No management advice is inferred from host lists.
* English Wikipedia species articles supplement habitat and plant-health terminology. A taxobox must confirm the binomial. Linked disease tables must explicitly identify the species. Article terms are candidates for review, particularly statements involving resistance, cultivars, geography or other species. Field 75 also accepts pest monitoring notes from six reviewed EPPO datasheets when the host record matches both the pest name and EPPO code. These notes describe the pest in general. It is not a treatment recommendation. Follow the article and linked page licenses and check the cited literature before reuse.
* Input names are never translated or substituted. Climate labels do not count as natural habitat. Empty lists, absent mentions, and an unavailable source contribute zero fields.

## Field map

| ID | JSON key |
| --- | --- |
| 1 | scientific_name |
| 2 | common_name_ro |
| 3 | common_name_en |
| 4 | scientific_synonyms |
| 5 | family |
| 6 | genus |
| 7 | order |
| 8 | taxonomic_status |
| 9 | native_regions |
| 10 | introduced_regions |
| 11 | observed_countries |
| 12 | natural_habitat |
| 33 | images |
| 69 | fungal_diseases |
| 70 | bacterial_diseases |
| 71 | viral_diseases |
| 72 | insect_pests |
| 73 | other_pests |
| 74 | symptoms |
| 75 | problem_management |

