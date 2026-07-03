import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { pool, closePool } from "../src/db/pool.js";
import { ingestionService } from "../src/services/ingestion-service.js";

const DEFAULT_SOURCE_NAME = "gov_kg_cleaned";

type Row = Record<string, string>;

type Options = {
  csvPath: string;
  limit: number;
  offset: number;
  sourceId: string | null;
  sourceName: string;
  resetSource: boolean;
};

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");

function requireValue(argv: string[], index: number, option: string): string {
  const value = argv[index + 1];
  if (!value || value.startsWith("--")) {
    throw new Error(`${option} requires a value`);
  }
  return value;
}

function parseArgs(argv: string[]): Options {
  const options: Options = {
    csvPath: path.resolve(repoRoot, "..", "gov_kg", "sag_runs", "cleaned_useful", "input", "documents.csv"),
    limit: 30,
    offset: 0,
    sourceId: null,
    sourceName: DEFAULT_SOURCE_NAME,
    resetSource: false
  };

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--csv") {
      options.csvPath = path.resolve(requireValue(argv, index, arg));
      index += 1;
    } else if (arg === "--limit") {
      options.limit = Number.parseInt(requireValue(argv, index, arg), 10);
      index += 1;
    } else if (arg === "--offset") {
      options.offset = Number.parseInt(requireValue(argv, index, arg), 10);
      index += 1;
    } else if (arg === "--source-id") {
      options.sourceId = requireValue(argv, index, arg);
      index += 1;
    } else if (arg === "--source-name") {
      options.sourceName = requireValue(argv, index, arg);
      index += 1;
    } else if (arg === "--reset-source") {
      options.resetSource = true;
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }

  if (!Number.isInteger(options.limit) || options.limit <= 0) {
    throw new Error("--limit must be a positive integer");
  }
  if (!Number.isInteger(options.offset) || options.offset < 0) {
    throw new Error("--offset must be a non-negative integer");
  }
  return options;
}

function parseCsv(text: string): Row[] {
  const records: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;

  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    const next = text[index + 1];
    if (inQuotes) {
      if (char === "\"" && next === "\"") {
        cell += "\"";
        index += 1;
      } else if (char === "\"") {
        inQuotes = false;
      } else {
        cell += char;
      }
      continue;
    }

    if (char === "\"") {
      inQuotes = true;
    } else if (char === ",") {
      row.push(cell);
      cell = "";
    } else if (char === "\n") {
      row.push(cell);
      records.push(row);
      row = [];
      cell = "";
    } else if (char !== "\r") {
      cell += char;
    }
  }

  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    records.push(row);
  }

  const [headers, ...data] = records;
  if (!headers || headers.length === 0) {
    return [];
  }
  return data
    .filter((record) => record.some((value) => value.trim().length > 0))
    .map((record) => Object.fromEntries(headers.map((header, index) => [header, record[index] ?? ""])));
}

function normalizeSpace(text: string | undefined): string {
  return (text ?? "").replace(/\s+/g, " ").trim();
}

function markdownForRow(row: Row): string {
  const title = normalizeSpace(row.title) || "Untitled government document";
  const region = [row.province_name, row.city_name, row.county_name].map(normalizeSpace).filter(Boolean).join(" ");
  const metadata = [
    `content_type: ${normalizeSpace(row.content_type)}`,
    `org_name: ${normalizeSpace(row.org_name)}`,
    `org_type: ${normalizeSpace(row.org_type)}`,
    `region: ${region}`,
    `url: ${normalizeSpace(row.url)}`,
    `gov_kg_id: ${normalizeSpace(row.id)}`,
    `source_document_id: ${normalizeSpace(row.source_document_id)}`
  ].filter((line) => !line.endsWith(": "));
  const lines = [
    `# ${title}`,
    "",
    metadata.join("; "),
    "",
    row.text?.trim() || title
  ];
  return lines.join("\n");
}

async function resetSource(sourceId: string): Promise<void> {
  await pool.query("delete from sources where id = $1", [sourceId]);
}

async function findSourceIdByName(sourceName: string): Promise<string | null> {
  const result = await pool.query(
    "select id from sources where name = $1 order by updated_at desc limit 1",
    [sourceName]
  );
  return result.rows[0]?.id ?? null;
}

async function resolveSourceId(options: Options): Promise<string> {
  if (options.sourceId) {
    return options.sourceId;
  }
  return await findSourceIdByName(options.sourceName) ?? randomUUID();
}

async function main(): Promise<void> {
  const options = parseArgs(process.argv.slice(2));
  const sourceId = await resolveSourceId(options);
  const csvText = await readFile(options.csvPath, "utf8");
  const rows = parseCsv(csvText);
  const selected = rows.slice(options.offset, options.offset + options.limit);

  if (options.resetSource) {
    await resetSource(sourceId);
  }

  console.log(JSON.stringify({
    sourceId,
    sourceName: options.sourceName,
    csvPath: options.csvPath,
    totalRows: rows.length,
    offset: options.offset,
    limit: options.limit,
    selected: selected.length,
    resetSource: options.resetSource
  }, null, 2));

  let imported = 0;
  for (const row of selected) {
    const title = normalizeSpace(row.title) || `gov_kg document ${imported + 1}`;
    const result = await ingestionService.ingestDocument({
      sourceId,
      title,
      content: markdownForRow(row),
      extract: true,
      metadata: {
        importer: "govkg-ingest",
        govkgId: row.id,
        sourceDocumentId: row.source_document_id,
        url: row.url,
        contentType: row.content_type,
        orgName: row.org_name,
        countyName: row.county_name,
        importRunId: randomUUID()
      }
    });
    imported += 1;
    console.log(JSON.stringify({
      imported,
      title,
      documentId: result.documentId,
      chunkCount: result.chunkCount,
      eventCount: result.eventCount
    }));
  }

  await pool.query(
    "update sources set name = $2, description = $3, updated_at = now() where id = $1",
    [sourceId, options.sourceName, "Imported from gov_kg cleaned useful_table CSV"]
  );
}

main()
  .catch((error: unknown) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closePool();
  });
