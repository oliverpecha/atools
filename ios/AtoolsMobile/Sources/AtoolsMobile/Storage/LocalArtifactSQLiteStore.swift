import Foundation
import SQLite3

public enum LocalArtifactSQLiteError: Error, Equatable {
    case openFailed(String)
    case execFailed(String)
    case prepareFailed(String)
    case bindFailed(String)
    case stepFailed(String)
    case closed
    case decodeFailed(String)
}

/// Cached envelope row: ArtifactStateEnvelope plus starred/lifecycle/expires_at metadata.
public struct CachedArtifactState: Codable, Sendable, Equatable {
    public var artifactId: String
    public var rev: Int
    public var schemaVer: Int
    public var starred: Bool
    public var lifecycle: LifecycleState
    public var expiresAt: String?
    public var data: [String: JSONValue]
    public var snapshotPNGPath: String?

    public var envelope: ArtifactStateEnvelope {
        ArtifactStateEnvelope(rev: rev, schemaVer: schemaVer, data: data)
    }

    public init(
        artifactId: String,
        rev: Int,
        schemaVer: Int,
        starred: Bool,
        lifecycle: LifecycleState,
        expiresAt: String?,
        data: [String: JSONValue],
        snapshotPNGPath: String? = nil
    ) {
        self.artifactId = artifactId
        self.rev = rev
        self.schemaVer = schemaVer
        self.starred = starred
        self.lifecycle = lifecycle
        self.expiresAt = expiresAt
        self.data = data
        self.snapshotPNGPath = snapshotPNGPath
    }

    enum CodingKeys: String, CodingKey {
        case artifactId = "artifact_id"
        case rev
        case schemaVer = "schema_ver"
        case starred
        case lifecycle
        case expiresAt = "expires_at"
        case data
        case snapshotPNGPath = "snapshot_png_path"
    }
}

/// Direct C SQLite3 WAL cache for instant <16ms offline launch and zero-cost local refreshes.
public final class LocalArtifactSQLiteStore: @unchecked Sendable {
    public static let launchBudgetMilliseconds = 16
    public static let journalModeWAL = "WAL"

    private var db: OpaquePointer?
    private let lock = NSLock()
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()
    private let sqliteTransient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    public let databasePath: String

    public init(databasePath: String) throws {
        self.databasePath = databasePath
        try openAndMigrate()
    }

    deinit {
        close()
    }

    public func close() {
        lock.lock()
        defer { lock.unlock() }
        if let db {
            sqlite3_close(db)
            self.db = nil
        }
    }

    public func upsertSession(_ session: SessionSummary) throws {
        let artifactJSON = try encodeJSON(session.artifactIds)
        try withStatement(
            """
            INSERT INTO sessions (session_id, title, lifecycle, starred, artifact_ids, updated_at_ms)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                title = excluded.title,
                lifecycle = excluded.lifecycle,
                starred = excluded.starred,
                artifact_ids = excluded.artifact_ids,
                updated_at_ms = excluded.updated_at_ms;
            """
        ) { stmt in
            try bindText(stmt, 1, session.sessionId)
            try bindText(stmt, 2, session.title)
            try bindText(stmt, 3, session.lifecycle.rawValue)
            sqlite3_bind_int(stmt, 4, session.starred ? 1 : 0)
            try bindText(stmt, 5, artifactJSON)
            if let updated = session.updatedAtMs {
                sqlite3_bind_int64(stmt, 6, updated)
            } else {
                sqlite3_bind_null(stmt, 6)
            }
            try stepDone(stmt)
        }
    }

    public func loadSessions() throws -> [SessionSummary] {
        try withStatement(
            """
            SELECT session_id, title, lifecycle, starred, artifact_ids, updated_at_ms
            FROM sessions
            ORDER BY starred DESC, updated_at_ms DESC, session_id ASC;
            """
        ) { stmt in
            var rows: [SessionSummary] = []
            while sqlite3_step(stmt) == SQLITE_ROW {
                let sessionId = columnText(stmt, 0)
                let title = columnText(stmt, 1)
                let lifecycle = LifecycleState(rawValue: columnText(stmt, 2)) ?? .ephemeral
                let starred = sqlite3_column_int(stmt, 3) != 0
                let artifactIds: [String] = try decodeJSON(columnText(stmt, 4))
                let updatedAtMs: Int64? = sqlite3_column_type(stmt, 5) == SQLITE_NULL
                    ? nil
                    : sqlite3_column_int64(stmt, 5)
                rows.append(
                    SessionSummary(
                        sessionId: sessionId,
                        title: title,
                        lifecycle: lifecycle,
                        starred: starred,
                        artifactIds: artifactIds,
                        updatedAtMs: updatedAtMs
                    )
                )
            }
            return rows
        }
    }

    public func upsertArtifact(_ artifact: ArtifactMeta) throws {
        try withStatement(
            """
            INSERT INTO artifacts (
                artifact_id, role, lifecycle, expires_at, starred, schema_ver, rev, dist_hash, dist_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                role = excluded.role,
                lifecycle = excluded.lifecycle,
                expires_at = excluded.expires_at,
                starred = excluded.starred,
                schema_ver = excluded.schema_ver,
                rev = excluded.rev,
                dist_hash = excluded.dist_hash,
                dist_url = excluded.dist_url;
            """
        ) { stmt in
            try bindText(stmt, 1, artifact.artifactId)
            try bindText(stmt, 2, artifact.role)
            try bindText(stmt, 3, artifact.lifecycle.rawValue)
            if let expiresAt = artifact.expiresAt {
                try bindText(stmt, 4, expiresAt)
            } else {
                sqlite3_bind_null(stmt, 4)
            }
            sqlite3_bind_int(stmt, 5, artifact.starred ? 1 : 0)
            sqlite3_bind_int(stmt, 6, Int32(artifact.schemaVer))
            sqlite3_bind_int(stmt, 7, Int32(artifact.rev))
            try bindText(stmt, 8, artifact.distHash)
            try bindText(stmt, 9, artifact.distUrl)
            try stepDone(stmt)
        }
    }

    public func loadArtifacts() throws -> [ArtifactMeta] {
        try withStatement(
            """
            SELECT artifact_id, role, lifecycle, expires_at, starred, schema_ver, rev, dist_hash, dist_url
            FROM artifacts
            ORDER BY starred DESC, artifact_id ASC;
            """
        ) { stmt in
            var rows: [ArtifactMeta] = []
            while sqlite3_step(stmt) == SQLITE_ROW {
                let expiresAt: String? = sqlite3_column_type(stmt, 3) == SQLITE_NULL
                    ? nil
                    : columnText(stmt, 3)
                rows.append(
                    ArtifactMeta(
                        artifactId: columnText(stmt, 0),
                        role: columnText(stmt, 1),
                        lifecycle: LifecycleState(rawValue: columnText(stmt, 2)) ?? .ephemeral,
                        expiresAt: expiresAt,
                        starred: sqlite3_column_int(stmt, 4) != 0,
                        schemaVer: Int(sqlite3_column_int(stmt, 5)),
                        rev: Int(sqlite3_column_int(stmt, 6)),
                        distHash: columnText(stmt, 7),
                        distUrl: columnText(stmt, 8)
                    )
                )
            }
            return rows
        }
    }

    public func upsertEnvelope(
        artifactId: String,
        envelope: ArtifactStateEnvelope,
        starred: Bool,
        lifecycle: LifecycleState,
        expiresAt: String?,
        snapshotPNGPath: String? = nil
    ) throws {
        let dataJSON = try encodeJSON(envelope.data)
        try withStatement(
            """
            INSERT INTO envelopes (
                artifact_id, rev, schema_ver, starred, lifecycle, expires_at, data_json, snapshot_png_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                rev = excluded.rev,
                schema_ver = excluded.schema_ver,
                starred = excluded.starred,
                lifecycle = excluded.lifecycle,
                expires_at = excluded.expires_at,
                data_json = excluded.data_json,
                snapshot_png_path = COALESCE(excluded.snapshot_png_path, envelopes.snapshot_png_path);
            """
        ) { stmt in
            try bindText(stmt, 1, artifactId)
            sqlite3_bind_int(stmt, 2, Int32(envelope.rev))
            sqlite3_bind_int(stmt, 3, Int32(envelope.schemaVer))
            sqlite3_bind_int(stmt, 4, starred ? 1 : 0)
            try bindText(stmt, 5, lifecycle.rawValue)
            if let expiresAt {
                try bindText(stmt, 6, expiresAt)
            } else {
                sqlite3_bind_null(stmt, 6)
            }
            try bindText(stmt, 7, dataJSON)
            if let snapshotPNGPath {
                try bindText(stmt, 8, snapshotPNGPath)
            } else {
                sqlite3_bind_null(stmt, 8)
            }
            try stepDone(stmt)
        }
    }

    public func loadEnvelope(artifactId: String) throws -> CachedArtifactState? {
        try withStatement(
            """
            SELECT artifact_id, rev, schema_ver, starred, lifecycle, expires_at, data_json, snapshot_png_path
            FROM envelopes
            WHERE artifact_id = ?
            LIMIT 1;
            """
        ) { stmt in
            try bindText(stmt, 1, artifactId)
            guard sqlite3_step(stmt) == SQLITE_ROW else {
                return nil
            }
            return try cachedState(from: stmt)
        }
    }

    public func loadAllEnvelopes() throws -> [CachedArtifactState] {
        try withStatement(
            """
            SELECT artifact_id, rev, schema_ver, starred, lifecycle, expires_at, data_json, snapshot_png_path
            FROM envelopes
            ORDER BY starred DESC, artifact_id ASC;
            """
        ) { stmt in
            var rows: [CachedArtifactState] = []
            while sqlite3_step(stmt) == SQLITE_ROW {
                rows.append(try cachedState(from: stmt))
            }
            return rows
        }
    }

    public func upsertSnapshotPNGPath(artifactId: String, path: String) throws {
        try withStatement(
            """
            INSERT INTO snapshots (artifact_id, snapshot_png_path)
            VALUES (?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET snapshot_png_path = excluded.snapshot_png_path;
            """
        ) { stmt in
            try bindText(stmt, 1, artifactId)
            try bindText(stmt, 2, path)
            try stepDone(stmt)
        }
        try withStatement(
            """
            UPDATE envelopes SET snapshot_png_path = ? WHERE artifact_id = ?;
            """
        ) { stmt in
            try bindText(stmt, 1, path)
            try bindText(stmt, 2, artifactId)
            try stepDone(stmt)
        }
    }

    public func loadSnapshotPNGPath(artifactId: String) throws -> String? {
        try withStatement(
            """
            SELECT snapshot_png_path FROM snapshots WHERE artifact_id = ? LIMIT 1;
            """
        ) { stmt in
            try bindText(stmt, 1, artifactId)
            guard sqlite3_step(stmt) == SQLITE_ROW else {
                return nil
            }
            if sqlite3_column_type(stmt, 0) == SQLITE_NULL {
                return nil
            }
            return columnText(stmt, 0)
        }
    }

    /// Offline launch snapshot: sessions, artifacts, envelopes, and PNG paths with no network.
    public func loadOfflineLaunchCache() throws -> (
        sessions: [SessionSummary],
        artifacts: [ArtifactMeta],
        envelopes: [CachedArtifactState]
    ) {
        (try loadSessions(), try loadArtifacts(), try loadAllEnvelopes())
    }

    private func openAndMigrate() throws {
        var handle: OpaquePointer?
        let flags = SQLITE_OPEN_CREATE | SQLITE_OPEN_READWRITE | SQLITE_OPEN_FULLMUTEX
        let rc = databasePath.withCString { cPath in
            sqlite3_open_v2(cPath, &handle, flags, nil)
        }
        guard rc == SQLITE_OK, let handle else {
            let message = handle.flatMap { sqlite3_errmsg($0) }.map { String(cString: $0) } ?? "sqlite3_open_v2 failed"
            if let handle {
                sqlite3_close(handle)
            }
            throw LocalArtifactSQLiteError.openFailed(message)
        }
        db = handle
        sqlite3_busy_timeout(handle, 250)
        try exec("PRAGMA journal_mode=WAL;")
        try exec("PRAGMA synchronous=NORMAL;")
        try exec("PRAGMA foreign_keys=ON;")
        try exec("PRAGMA temp_store=MEMORY;")
        try exec(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY NOT NULL,
                title TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                starred INTEGER NOT NULL,
                artifact_ids TEXT NOT NULL,
                updated_at_ms INTEGER
            );
            """
        )
        try exec(
            """
            CREATE TABLE IF NOT EXISTS artifacts (
                artifact_id TEXT PRIMARY KEY NOT NULL,
                role TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                expires_at TEXT,
                starred INTEGER NOT NULL,
                schema_ver INTEGER NOT NULL,
                rev INTEGER NOT NULL,
                dist_hash TEXT NOT NULL,
                dist_url TEXT NOT NULL
            );
            """
        )
        try exec(
            """
            CREATE TABLE IF NOT EXISTS envelopes (
                artifact_id TEXT PRIMARY KEY NOT NULL,
                rev INTEGER NOT NULL,
                schema_ver INTEGER NOT NULL,
                starred INTEGER NOT NULL,
                lifecycle TEXT NOT NULL,
                expires_at TEXT,
                data_json TEXT NOT NULL,
                snapshot_png_path TEXT
            );
            """
        )
        try exec(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                artifact_id TEXT PRIMARY KEY NOT NULL,
                snapshot_png_path TEXT NOT NULL
            );
            """
        )
        try exec("CREATE INDEX IF NOT EXISTS idx_artifacts_lifecycle ON artifacts(lifecycle);")
        try exec("CREATE INDEX IF NOT EXISTS idx_envelopes_starred ON envelopes(starred);")
    }

    private func cachedState(from stmt: OpaquePointer) throws -> CachedArtifactState {
        let data: [String: JSONValue] = try decodeJSON(columnText(stmt, 6))
        let expiresAt: String? = sqlite3_column_type(stmt, 5) == SQLITE_NULL ? nil : columnText(stmt, 5)
        let snapshot: String? = sqlite3_column_type(stmt, 7) == SQLITE_NULL ? nil : columnText(stmt, 7)
        return CachedArtifactState(
            artifactId: columnText(stmt, 0),
            rev: Int(sqlite3_column_int(stmt, 1)),
            schemaVer: Int(sqlite3_column_int(stmt, 2)),
            starred: sqlite3_column_int(stmt, 3) != 0,
            lifecycle: LifecycleState(rawValue: columnText(stmt, 4)) ?? .ephemeral,
            expiresAt: expiresAt,
            data: data,
            snapshotPNGPath: snapshot
        )
    }

    private func exec(_ sql: String) throws {
        guard let db else { throw LocalArtifactSQLiteError.closed }
        var err: UnsafeMutablePointer<CChar>?
        let rc = sqlite3_exec(db, sql, nil, nil, &err)
        if rc != SQLITE_OK {
            let message = err.map { String(cString: $0) } ?? "sqlite3_exec failed"
            sqlite3_free(err)
            throw LocalArtifactSQLiteError.execFailed(message)
        }
    }

    private func withStatement<T>(_ sql: String, body: (OpaquePointer) throws -> T) throws -> T {
        lock.lock()
        defer { lock.unlock() }
        guard let db else { throw LocalArtifactSQLiteError.closed }
        var stmt: OpaquePointer?
        let rc = sqlite3_prepare_v2(db, sql, -1, &stmt, nil)
        guard rc == SQLITE_OK, let stmt else {
            let message = sqlite3_errmsg(db).map { String(cString: $0) } ?? "sqlite3_prepare_v2 failed"
            throw LocalArtifactSQLiteError.prepareFailed(message)
        }
        defer { sqlite3_finalize(stmt) }
        return try body(stmt)
    }

    private func bindText(_ stmt: OpaquePointer, _ index: Int32, _ value: String) throws {
        let rc = value.withCString { cstr in
            sqlite3_bind_text(stmt, index, cstr, -1, sqliteTransient)
        }
        if rc != SQLITE_OK {
            throw LocalArtifactSQLiteError.bindFailed("sqlite3_bind_text failed at \(index)")
        }
    }

    private func stepDone(_ stmt: OpaquePointer) throws {
        let rc = sqlite3_step(stmt)
        if rc != SQLITE_DONE {
            throw LocalArtifactSQLiteError.stepFailed("sqlite3_step expected DONE, got \(rc)")
        }
    }

    private func columnText(_ stmt: OpaquePointer, _ index: Int32) -> String {
        guard let cstr = sqlite3_column_text(stmt, index) else { return "" }
        return String(cString: cstr)
    }

    private func encodeJSON<T: Encodable>(_ value: T) throws -> String {
        let data = try encoder.encode(value)
        guard let text = String(data: data, encoding: .utf8) else {
            throw LocalArtifactSQLiteError.decodeFailed("utf8 encode failed")
        }
        return text
    }

    private func decodeJSON<T: Decodable>(_ text: String) throws -> T {
        guard let data = text.data(using: .utf8) else {
            throw LocalArtifactSQLiteError.decodeFailed("utf8 decode failed")
        }
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw LocalArtifactSQLiteError.decodeFailed(String(describing: error))
        }
    }
}
