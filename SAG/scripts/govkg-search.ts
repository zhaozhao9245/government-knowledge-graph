import { pool, closePool } from "../src/db/pool.js";
import { searchService } from "../src/services/search-service.js";

const DEFAULT_SOURCE_NAME = "gov_kg_cleaned";

function readArg(name: string): string | null {
  const index = process.argv.indexOf(name);
  if (index < 0) {
    return null;
  }
  return process.argv[index + 1] ?? null;
}

async function resolveSourceId(): Promise<string> {
  const explicitSourceId = readArg("--source-id");
  if (explicitSourceId) {
    return explicitSourceId;
  }
  const sourceName = readArg("--source-name") ?? DEFAULT_SOURCE_NAME;
  const result = await pool.query(
    "select id from sources where name = $1 order by updated_at desc limit 1",
    [sourceName]
  );
  const sourceId = result.rows[0]?.id;
  if (!sourceId) {
    throw new Error(`SAG source not found by name: ${sourceName}`);
  }
  return sourceId;
}

function readQuery(): string {
  const query = process.argv.slice(2)
    .filter((arg, index, argv) => {
      const previous = argv[index - 1];
      return !arg.startsWith("--") && previous !== "--source-id" && previous !== "--source-name" && previous !== "--top-k";
    })
    .join(" ")
    .trim();
  return query || "Which transport or public service policies were published by the district government office?";
}

async function main(): Promise<void> {
  const sourceId = await resolveSourceId();
  const topK = Number.parseInt(readArg("--top-k") ?? "5", 10);
  const result = await searchService.search({
    query: readQuery(),
    sourceIds: [sourceId],
    strategy: "multi",
    searchMode: "fast",
    topK,
    returnTrace: true
  });
  console.log(JSON.stringify(result, null, 2));
}

main()
  .catch((error: unknown) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closePool();
  });
