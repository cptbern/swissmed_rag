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
        ? hits.map((h: any, i: number) => `[${i + 1}] ${h.description}  ${h.section_title}\n${h.url}\n${h.text}`).join("\n\n")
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
