import Foundation

public enum MobileAPIError: Error, Equatable {
    case originRejected(String)
    case invalidURL
    case httpStatus(Int)
    case conflictHotReload
    case decodingFailed
}

public struct CookieExchangeResponse: Codable, Sendable, Equatable {
    public var ok: Bool
    public var artifactId: String?

    public init(ok: Bool, artifactId: String?) {
        self.ok = ok
        self.artifactId = artifactId
    }

    enum CodingKeys: String, CodingKey {
        case ok
        case artifactId = "artifact_id"
    }
}

public enum OriginPolicy {
    public static let debugLoopback = "http://localhost:8787"

    public static func validate(_ url: URL) throws {
        guard let scheme = url.scheme?.lowercased(), let host = url.host?.lowercased() else {
            throw MobileAPIError.originRejected(url.absoluteString)
        }

        #if DEBUG
        if url.absoluteString.hasPrefix("http://localhost:8787")
            || (scheme == "http" && host == "localhost" && url.port == 8787)
        {
            return
        }
        #else
        if scheme == "http" || host == "localhost" {
            throw MobileAPIError.originRejected(url.absoluteString)
        }
        #endif

        guard scheme == "https" else {
            throw MobileAPIError.originRejected(url.absoluteString)
        }
        guard isWidgetOrigin(host: host) else {
            throw MobileAPIError.originRejected(url.absoluteString)
        }
    }

    public static func isWidgetOrigin(host: String) -> Bool {
        let parts = host.split(separator: ".")
        guard parts.count >= 3 else { return false }
        guard parts[1] == "widgets" else { return false }
        let leaf = parts[0]
        guard let sep = leaf.range(of: "--") else { return false }
        let hash = leaf[..<sep.lowerBound]
        let aid = leaf[sep.upperBound...]
        return !hash.isEmpty && !aid.isEmpty
    }

    public static func resolveBaseURL(_ raw: String) throws -> URL {
        guard let url = URL(string: raw) else {
            throw MobileAPIError.invalidURL
        }
        try validate(url)
        return url
    }
}

public final class MobileApiClient: @unchecked Sendable {
    public let baseURL: URL
    private let session: URLSession
    private let decoder: JSONDecoder
    private let encoder: JSONEncoder

    public init(baseURL: URL, session: URLSession? = nil) throws {
        try OriginPolicy.validate(baseURL)
        self.baseURL = baseURL
        if let session {
            self.session = session
        } else {
            let configuration = URLSessionConfiguration.ephemeral
            configuration.httpCookieAcceptPolicy = .always
            configuration.httpShouldSetCookies = true
            configuration.httpCookieStorage = HTTPCookieStorage()
            self.session = URLSession(configuration: configuration)
        }
        self.decoder = JSONDecoder()
        self.encoder = JSONEncoder()
    }

    public convenience init(baseURLString: String) throws {
        try self.init(baseURL: OriginPolicy.resolveBaseURL(baseURLString))
    }

    public var cookieStorage: HTTPCookieStorage? {
        session.configuration.httpCookieStorage
    }

    public func cookies(for artifactId: String) -> [HTTPCookie] {
        let cookies = cookieStorage?.cookies ?? []
        return cookies.filter { cookie in
            cookie.name.contains(artifactId) || cookie.path.contains(artifactId) || cookie.domain.contains(artifactId)
        }
    }

    public func exchangeCookie(token: String, artifactId: String) async throws -> CookieExchangeResponse {
        let url = try endpoint("/v1/auth/cookie")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let body: [String: String] = [
            "token": token,
            "artifact_id": artifactId,
        ]
        request.httpBody = try JSONSerialization.data(withJSONObject: body, options: [])
        let (data, response) = try await session.data(for: request)
        try Self.throwIfNeeded(response)
        do {
            return try decoder.decode(CookieExchangeResponse.self, from: data)
        } catch {
            return CookieExchangeResponse(ok: true, artifactId: artifactId)
        }
    }

    public func postAction(_ action: MobileActionRequest) async throws -> ArtifactStateEnvelope {
        let url = try endpoint("/v1/actions")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try encoder.encode(action)
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw MobileAPIError.httpStatus(-1)
        }
        if http.statusCode == 409 {
            throw MobileAPIError.conflictHotReload
        }
        try Self.throwIfNeeded(response)
        do {
            return try decoder.decode(ArtifactStateEnvelope.self, from: data)
        } catch {
            throw MobileAPIError.decodingFailed
        }
    }

    public func fetchState(artifactId: String) async throws -> ArtifactStateEnvelope {
        var components = URLComponents(url: try endpoint("/v1/artifacts/\(artifactId)/state"), resolvingAgainstBaseURL: false)
        components?.queryItems = [URLQueryItem(name: "artifact_id", value: artifactId)]
        guard let url = components?.url else {
            throw MobileAPIError.invalidURL
        }
        try OriginPolicy.validate(url)
        let (data, response) = try await session.data(from: url)
        try Self.throwIfNeeded(response)
        do {
            return try decoder.decode(ArtifactStateEnvelope.self, from: data)
        } catch {
            throw MobileAPIError.decodingFailed
        }
    }

    func endpoint(_ path: String) throws -> URL {
        guard let url = URL(string: path, relativeTo: baseURL)?.absoluteURL else {
            throw MobileAPIError.invalidURL
        }
        try OriginPolicy.validate(url)
        return url
    }

    func bytes(for request: URLRequest) async throws -> (URLSession.AsyncBytes, URLResponse) {
        try await session.bytes(for: request)
    }

    static func throwIfNeeded(_ response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse else {
            throw MobileAPIError.httpStatus(-1)
        }
        guard (200..<300).contains(http.statusCode) else {
            throw MobileAPIError.httpStatus(http.statusCode)
        }
    }
}
