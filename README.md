# swissmed-rag

## About
Ingestion pipeline for Swiss SmPC (Fachinformation) documents from the [Swissmedic AIPS download](https://download.swissmedicinfo.ch/). The AIPS XML is only a manifest of links; document text is fetched from the HTML URLs it lists. These are stored and citable as hyperlinked references to the original documents.

## Setup
### Current requirements
- Python 3.15 (packages -> requirements.txt)
- (local) LLM server
  - embedding tested with Ollama (bge-m3) + FTS5
  - chat model according to hardware and preferences (qwen3 gen does a great job)
- [SQLite](https://www.sqlite.org/)
- Optional: [Pi](https://pi.dev/) as harness and CLI for debugging (currently on 1.5)

### sample call chain

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Activate the environment and use `swissmed_rag.cli` to setup, maintain, and use the system:

```
python -m swissmed_rag.cli sync AipsDownload_[YYYYMMDD].xml   # use for initial run and subsequent updates
python -m swissmed_rag.cli fetch                            # download pending docs (resumable)
python -m swissmed_rag.cli fetch --like Lithiofor --like Brufen --lang de   # targeted fetch by product name (for testing)
python -m swissmed_rag.cli parse                            # chunks + substances + ATC into SQLite
python -m swissmed_rag.cli index                            # embed chunks with Ollama (bge-m3) + FTS5; resumable
python -m swissmed_rag.cli search "Lithium NSAR" --section interactions -k 5   # German only; --lang fr or --lang all
# add --json for machine-readable output (array of hits with full text)
python -m swissmed_rag.cli ask "Do ibuprofen 400 mg bid, Aspirin cardio 100 mg qd and Lithium interact?" --show-evidence
# --show-thinking additionally prints the model's reasoning (off by default), if it emits any
python -m swissmed_rag.cli status
python -m swissmed_rag.cli inspect data/html/<hash>.html    # check section detection
```

Long-running commands (`fetch`, `parse`, `index`) show a progress line on stderr:
`index 1234/5061 (24%) | 3.2/s | ETA 0:19:50 | elapsed 0:06:25 | failed 0 | embedding <product> (31 chunks)`.

On a Mac, consider running with `caffeinate` to keep the system up:

```bash
(.venv) user@FMBP swissmedic % caffeinate -i python -m swissmed_rag.cli index                                                            
index 12/5270 (0%) | 0.4/s | ETA 2:29:55 | elapsed 0:00:33 | embedding Atorvastatin Ezetimib Zentiva® Tabletten (62 chunks)      
```

On a terminal it is rewritten in place and refreshed every second (so you can see the process is alive during a slow
step); when piped or redirected, a plain line is written every 30 s. `--quiet` (a global option, put it before the
command: `python -m swissmed_rag.cli --quiet index`) turns it off and leaves only the final summary.

Update cycle: run `sync` + `fetch` with each new manifest.
New or revised docs (new URL or changed `Period/Start`) become `pending`; docs that
disappear become `withdrawn` (history kept, `valid_to` set); unchanged docs are skipped.
Changed content with an identical hash is not re-embedded.

Local index: requires `ollama pull bge-m3`. Retrieval is hybrid (FTS5 BM25 + dense vectors, reciprocal rank fusion),
with optional filters on canonical section key and substance. All data stays in `data/state.sqlite`.
`profile` retrieves source-linked excerpts for CYP3A, CYP2D6, CYP2C19, CYP2C9, CYP2B6, CYP1A2, P-gp, and other metabolism
and transport terms for multiple substances in one call. Pathway statuses distinguish direct
`supported` evidence, explicit negation, mere `mention_only`, and `not_found`. A `mention_only`
result does not establish involvement, and `not_found` is not evidence of absence.

Query layer (`ask`): drugs, brands and classes in the question are resolved against the indexed documents
(`lexicon.py`; classes = ATC prefixes + aliases in `classes.py`). Interaction questions are answered pairwise from the
interaction/contraindication/warning chunks of each drug that mention the other drug or its class; other questions
(pregnancy, contraindications, adverse effects, mechanism, pharmacokinetics, dosage, overdose, driving, indications,
composition, preclinical) use hybrid search restricted to the recognised product's documents and the matching section,
falling back to the whole document; anything else searches all sections. A local Ollama chat model
(`--chat-model`, default `qwen3:30b-a3b`) answers only from the numbered excerpts and must cite them.
No evidence found means the model is not called.

Refer to the .yaml files for issues with drug classes or comprehension.

## Interfacing with pi harness
For inspection and evaluation of chat models. 
`swissmed_rag.cli` can return JSON so it's easy to interface with harnesses such as 'pi'. To keep completely local and conservative, use the following `.pi/settings.json`:

```json
{
  "defaultTools": ["read", "swissmed_search", "swissmed_profile", "swissmed_basel"],
  "skills": { "disableGlobalSkills": true, "enabled": ["swissmed"] }
}
```

### 1. Check setup
Assuming everything is downloaded, and indexed:

````
ollama serve   # make sure bge-m3 is pulled!
python -m swissmed_rag.cli --db data/state.sqlite search "Lithium NSAR" --section interactions -k 3 --json
````

### 2. Create extension
Landing spot (check your pi version:
```
mkdir -p ~/.pi/agent/extensions && cd ~/.pi/agent/extensions
```

Create `swissmed.ts` TypeScript:

```ts
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { Type } from "typebox";

const run = promisify(execFile);
const REPO = process.env.SWISSMED_REPO ?? "/path/to/SwissmedicRAG";
const DB = process.env.SWISSMED_DB ?? `${REPO}/data/state.sqlite`;
const PYTHON = process.env.SWISSMED_PYTHON ?? `${REPO}/.venv/bin/python`;
const NOT_FOUND = "In den vorliegenden Fachinformationen nicht gefunden.";

export default function (pi: any) {
  pi.registerTool({
    name: "swissmed_search",
    label: "Swissmedic search",
    description:
      "ONLY source for drug questions. For multi-drug metabolism/transport (CYP, P-gp) tables use swissmed_profile instead. Returns numbered excerpts from Swiss SmPCs (Fachinformationen). " +
      "Answer strictly from these excerpts, no own knowledge. Cite every statement as [n] and list product, " +
      "section and URL of each cited excerpt. For interactions search each substance separately " +
      `(substance=..., section="interactions"). If nothing relevant is returned, answer: '${NOT_FOUND}'`,
    parameters: Type.Object({
      query: Type.String(),
      limit: Type.Optional(Type.Number({ description: "default 5" })),
      section: Type.Optional(Type.String({ description: "one of: composition, indications, dosage, contraindications, warnings, interactions, pregnancy, driving, adverse_effects, overdose, properties, pharmacokinetics, preclinical (metabolism/CYP/transport: pharmacokinetics or interactions; omit if unsure)" })),
      substance: Type.Optional(Type.String({ description: "Substance name (INN or Latin; endings tolerated)" })),
      atc: Type.Optional(Type.String({ description: "ATC code prefix, e.g. C01BD01 or N06A (language independent)" })),
      lang: Type.Optional(Type.String({ description: "default de; 'all' for every language" })),
    }),
    execute: async (_id: string, p: any) => {
      const args = ["-m", "swissmed_rag.cli", "--db", DB, "search", p.query, "-k", String(p.limit ?? 5), "--json"];
      if (p.section) args.push("--section", p.section);
      if (p.substance) args.push("--substance", p.substance);
      if (p.atc) args.push("--atc", p.atc);
      if (p.lang) args.push("--lang", p.lang);
      const { stdout } = await run(PYTHON, args, { cwd: REPO, maxBuffer: 20e6 });
      const hits = JSON.parse(stdout);
      const text = hits.length
        ? hits.map((h: any, i: number) => `[${i + 1}] ${h.description} – ${h.section_title}\n${h.url}\n${h.text}`).join("\n\n")
        : `NO RESULTS. Answer exactly: ${NOT_FOUND}`;
      return { content: [{ type: "text" as const, text }], details: undefined };
    },
  });

  pi.registerTool({
    name: "swissmed_profile",
    label: "Swissmedic metabolism profile",
    description:
      "Retrieve metabolism and transport excerpts from Swiss product information for multiple drugs. " +
      "Use this for pathway tables. Only mark a pathway when supported by returned excerpts; " +
      "'not_found' means not found in the indexed documents, not that the pathway is absent. " +
      "Do not substitute general knowledge or web sources.",
    parameters: Type.Object({
      substances: Type.Array(Type.String(), { description: "Drug names or INNs" }),
      lang: Type.Optional(Type.String({ description: "document language (default de)" })),
      per_pathway: Type.Optional(Type.Number({ description: "excerpts per pathway, 1-10 (default 2)" })),
    }),
    execute: async (_id: string, p: any) => {
      const args = ["-m", "swissmed_rag.cli", "--db", DB, "profile", ...p.substances];
      if (p.lang) args.push("--lang", p.lang);
      if (p.per_pathway) args.push("--per-pathway", String(p.per_pathway));
      const { stdout } = await run(PYTHON, args, { cwd: REPO, maxBuffer: 20e6 });
      return { content: [{ type: "text" as const, text: stdout }], details: undefined };
    },
  });

  pi.registerTool({
    name: "swissmed_basel",
    label: "Basel cocktail table",
    description:
      "Basel-cocktail pathway table (CYP1A2, CYP2B6, CYP2C9, CYP2C19, CYP2D6, CYP3A, P-gp) for one or more drugs, " +
      "built from Swiss product information. Returns a finished markdown table with legend and sources: " +
      "reproduce it unchanged. Never add marks from own knowledge or the web.",
    parameters: Type.Object({
      substances: Type.Array(Type.String(), { description: "Drug names or INNs, no doses" }),
      lang: Type.Optional(Type.String({ description: "document language (default de)" })),
    }),
    execute: async (_id: string, p: any) => {
      const args = ["-m", "swissmed_rag.cli", "--db", DB, "basel", ...p.substances];
      if (p.lang) args.push("--lang", p.lang);
      const { stdout } = await run(PYTHON, args, { cwd: REPO, maxBuffer: 20e6 });
      return { content: [{ type: "text" as const, text: stdout }], details: undefined };
    },
  });
}
```
Check the import and registration API against your installed Pi version. If Python isn't the interpreter
with the requirements installed, set `SWISSMED_PYTHON` to the venv interpreter.

### 3. Run

```bash
export SWISSMED_REPO=/path/to/SwissmedicRAG
pi
```

Ask something like "Interaktionen von Lithium mit NSAR?" or request a metabolism table for several drugs.
The agent should call the corresponding Swissmedic tool and use the returned source URLs.

### Basel cocktail table

`python -m swissmed_rag.cli basel Amiodaron Rivaroxaban Dabigatran Duloxetin` prints the table
(CYP1A2, 2B6, 2C9, 2C19, 2D6, 3A, P-gp, other, sources) as markdown. The cells are rendered by code
from `profile` evidence, not by the model. In Pi, add the `swissmed_basel` tool (snippet above) and copy
`.pi/prompts/basel.md` to `~/.pi/agent/prompts/` (or keep it in the project's `.pi/prompts/`);
then type `/basel Amiodaron, Rivaroxaban, Dabigatran, Duloxetin`.

### Optional ideas

Add a system-prompt line telling the agent to use Swissmedic tools for Swiss drug questions and to cite the URL.
Use the Python venv's interpreter in run(...) if you have one.
