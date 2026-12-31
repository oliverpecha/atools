import Foundation

public final class RunSSEStream: @unchecked Sendable {
    public let client: MobileApiClient
    public private(set) var lastSeq: Int
    private let decoder: JSONDecoder
    private var reconnectDelayNs: UInt64

    public init(client: MobileApiClient, lastSeq: Int = 0, reconnectDelayNs: UInt64 = 500_000_000) {
        self.client = client
        self.lastSeq = lastSeq
        self.decoder = JSONDecoder()
        self.reconnectDelayNs = reconnectDelayNs
    }

    public func events(runId: String) -> AsyncThrowingStream<RunEventFrame, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                await self.pump(runId: runId, continuation: continuation)
            }
            continuation.onTermination = { _ in
                task.cancel()
            }
        }
    }

    private func pump(
        runId: String,
        continuation: AsyncThrowingStream<RunEventFrame, Error>.Continuation
    ) async {
        while !Task.isCancelled {
            do {
                try await readOnce(runId: runId, continuation: continuation)
            } catch is CancellationError {
                continuation.finish()
                return
            } catch {
                if Task.isCancelled {
                    continuation.finish()
                    return
                }
                try? await Task.sleep(nanoseconds: reconnectDelayNs)
            }
        }
        continuation.finish()
    }

    private func readOnce(
        runId: String,
        continuation: AsyncThrowingStream<RunEventFrame, Error>.Continuation
    ) async throws {
        let url = try streamURL(runId: runId, afterSeq: lastSeq)
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        if lastSeq > 0 {
            request.setValue(String(lastSeq), forHTTPHeaderField: "Last-Event-ID")
        }

        let (bytes, response) = try await client.bytes(for: request)
        try MobileApiClient.throwIfNeeded(response)

        var dataLines: [String] = []
        for try await line in bytes.lines {
            if Task.isCancelled {
                throw CancellationError()
            }
            if line.isEmpty {
                if let frame = decodeEvent(dataLines.joined(separator: "\n")) {
                    if frame.seq > lastSeq {
                        lastSeq = frame.seq
                        continuation.yield(frame)
                    }
                }
                dataLines.removeAll(keepingCapacity: true)
                continue
            }
            if line.hasPrefix(":") {
                continue
            }
            if line.hasPrefix("data:") {
                let value = String(line.dropFirst(5)).trimmingCharacters(in: .whitespaces)
                dataLines.append(value)
            }
        }
    }

    func streamURL(runId: String, afterSeq: Int) throws -> URL {
        let path = "/v1/runs/\(runId)/events"
        guard var components = URLComponents(url: try client.endpoint(path), resolvingAgainstBaseURL: false) else {
            throw MobileAPIError.invalidURL
        }
        components.queryItems = [URLQueryItem(name: "after_seq", value: String(afterSeq))]
        guard let url = components.url else {
            throw MobileAPIError.invalidURL
        }
        try OriginPolicy.validate(url)
        return url
    }

    private func decodeEvent(_ raw: String) -> RunEventFrame? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let data = trimmed.data(using: .utf8) else {
            return nil
        }
        return try? decoder.decode(RunEventFrame.self, from: data)
    }
}
