/**
 * Opening a chat's SQLite store as a viewer, on a read-only connection.
 *
 * A writable connection begins every transaction with `BEGIN IMMEDIATE`, and
 * Pi durable's storage open runs its migrations in one, so a writable viewer
 * takes the write lock: it waits on (and, through node:sqlite's synchronous busy
 * wait, freezes the process for) a turn's write transaction, and makes the turn
 * wait on it in turn. A read-only connection begins deferred and, in WAL mode,
 * reads its snapshot beside the writer without either waiting.
 *
 * pi-durable 1.11 cannot open its storage over a read-only connection by itself:
 * `SqliteStorage.open` always runs its migration transaction, and a read-only
 * connection refuses that transaction's `INSERT OR IGNORE` of the version row
 * even when the row exists. Over a schema already at the current version every
 * write of that transaction changes nothing, so `CurrentSchemaReader` skips them.
 * A store that still needs a migration (or that this check cannot read) opens on
 * a writable connection instead, as before.
 */
import {
  CURRENT_SQLITE_SCHEMA_VERSION,
  SqliteStorage,
  type SqliteDatabase,
  type SqliteExecutor,
  type SqliteValue,
} from "@earendil-works/pi-durable/storage/sqlite";
import {
  openNodeSqliteDatabase,
  openNodeSqliteStorage,
} from "@earendil-works/pi-durable/storage/sqlite/node";

/** The table where Pi durable's SQLite storage records its schema version (default prefix). */
const SCHEMA_TABLE = "durable_schema";

/**
 * A read-only database whose first transaction, the storage open's migration
 * transaction, runs its reads and skips its writes. Only built over a schema
 * at the current version, where those writes change nothing.
 */
class CurrentSchemaReader implements SqliteDatabase {
  private migrated = false;

  constructor(private readonly db: SqliteDatabase) {}

  exec(sql: string): Promise<void> {
    return this.db.exec(sql);
  }

  run(sql: string, ...params: SqliteValue[]): Promise<void> {
    return this.db.run(sql, ...params);
  }

  runCounted(sql: string, ...params: SqliteValue[]): Promise<number> {
    return this.db.runCounted(sql, ...params);
  }

  get<T extends object>(sql: string, ...params: SqliteValue[]): Promise<T | undefined> {
    return this.db.get<T>(sql, ...params);
  }

  all<T extends object>(sql: string, ...params: SqliteValue[]): Promise<T[]> {
    return this.db.all<T>(sql, ...params);
  }

  transaction<T>(callback: (transaction: SqliteExecutor) => Promise<T>): Promise<T> {
    if (this.migrated) return this.db.transaction(callback);
    this.migrated = true;
    return this.db.transaction((transaction) =>
      callback({
        exec: async () => {},
        run: async () => {},
        runCounted: async () => 0,
        get: (sql, ...params) => transaction.get(sql, ...params),
        all: (sql, ...params) => transaction.all(sql, ...params),
      }),
    );
  }

  close(): Promise<void> {
    return this.db.close();
  }
}

/** The schema version stored in `db`, or undefined when it cannot be read. */
async function storedSchemaVersion(db: SqliteDatabase): Promise<number | undefined> {
  try {
    const row = await db.get<{ version: number }>(
      `SELECT version FROM ${SCHEMA_TABLE} WHERE singleton = 1`,
    );
    return row?.version;
  } catch {
    return undefined;
  }
}

/**
 * Open the existing store at `path` for reading. `readOnly` false: the store
 * needed a migration and was opened on a writable connection, which took the
 * write lock for its open.
 */
export async function openStoreForReading(
  path: string,
  busyTimeoutMs: number,
): Promise<{ storage: SqliteStorage; readOnly: boolean }> {
  const db = await openNodeSqliteDatabase(path, { mode: "read-only", busyTimeoutMs });
  if ((await storedSchemaVersion(db)) === CURRENT_SQLITE_SCHEMA_VERSION) {
    return { storage: await SqliteStorage.open(new CurrentSchemaReader(db)), readOnly: true };
  }
  await db.close();
  return { storage: await openNodeSqliteStorage(path, { busyTimeoutMs }), readOnly: false };
}
