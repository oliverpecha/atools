import Foundation
import SwiftUI
import WebKit

public struct ZeroBridgeTaskWebView: UIViewRepresentable {
    public let artifact: ArtifactMeta
    public let cookies: [HTTPCookie]
    public let pool: WebViewLRUPool

    public init(artifact: ArtifactMeta, cookies: [HTTPCookie], pool: WebViewLRUPool) {
        self.artifact = artifact
        self.cookies = cookies
        self.pool = pool
    }

    public func makeCoordinator() -> Coordinator {
        Coordinator(artifact: artifact)
    }

    public func makeUIView(context: Context) -> WKWebView {
        let webView = pool.acquire(for: artifact)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        context.coordinator.attach(webView: webView, cookies: cookies)
        return webView
    }

    public func updateUIView(_ webView: WKWebView, context: Context) {
        context.coordinator.artifact = artifact
        if webView.url?.absoluteString != artifact.distUrl {
            context.coordinator.attach(webView: webView, cookies: cookies)
        }
    }

    public static func dismantleUIView(_ webView: WKWebView, coordinator: Coordinator) {
        webView.navigationDelegate = nil
        webView.uiDelegate = nil
        webView.stopLoading()
    }

    @MainActor
    public final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        var artifact: ArtifactMeta

        init(artifact: ArtifactMeta) {
            self.artifact = artifact
        }

        func attach(webView: WKWebView, cookies: [HTTPCookie]) {
            Task { @MainActor in
                await self.bootstrapCookies(on: webView, cookies: cookies)
                self.loadArtifact(in: webView)
            }
        }

        func bootstrapCookies(on webView: WKWebView, cookies: [HTTPCookie]) async {
            let store = webView.configuration.websiteDataStore.httpCookieStore
            let scoped = cookies.filter { cookie in
                Self.cookieMatchesArtifact(cookie, artifact: artifact)
            }
            for cookie in scoped {
                await store.setCookie(cookie)
            }
        }

        func loadArtifact(in webView: WKWebView) {
            guard let url = URL(string: artifact.distUrl) else { return }
            do {
                try OriginPolicy.validate(url)
            } catch {
                return
            }
            webView.load(URLRequest(url: url))
        }

        public func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            guard let url = navigationAction.request.url else {
                decisionHandler(.cancel)
                return
            }
            if Self.isDeniedScheme(url) {
                decisionHandler(.cancel)
                return
            }
            do {
                try OriginPolicy.validate(url)
            } catch {
                decisionHandler(.cancel)
                return
            }
            guard Self.sameArtifactOrigin(url, artifact: artifact) else {
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        public func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationResponse: WKNavigationResponse,
            decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
        ) {
            guard let url = navigationResponse.response.url else {
                decisionHandler(.cancel)
                return
            }
            if Self.isDeniedScheme(url) {
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        public func webView(
            _ webView: WKWebView,
            createWebViewWith configuration: WKWebViewConfiguration,
            for navigationAction: WKNavigationAction,
            windowFeatures: WKWindowFeatures
        ) -> WKWebView? {
            nil
        }

        public func webView(
            _ webView: WKWebView,
            requestMediaCapturePermissionFor origin: WKSecurityOrigin,
            initiatedByFrame frame: WKFrameInfo,
            type: WKMediaCaptureType,
            decisionHandler: @escaping (WKPermissionDecision) -> Void
        ) {
            decisionHandler(.deny)
        }

        public func webView(
            _ webView: WKWebView,
            requestDeviceOrientationAndMotionPermissionFor origin: WKSecurityOrigin,
            initiatedByFrame frame: WKFrameInfo,
            decisionHandler: @escaping (WKPermissionDecision) -> Void
        ) {
            decisionHandler(.deny)
        }

        static func isDeniedScheme(_ url: URL) -> Bool {
            let scheme = (url.scheme ?? "").lowercased()
            if scheme == "https" {
                return false
            }
            #if DEBUG
            if scheme == "http", url.host?.lowercased() == "localhost" {
                return false
            }
            #endif
            return true
        }

        static func sameArtifactOrigin(_ url: URL, artifact: ArtifactMeta) -> Bool {
            guard let dist = URL(string: artifact.distUrl) else { return false }
            return url.scheme?.lowercased() == dist.scheme?.lowercased()
                && url.host?.lowercased() == dist.host?.lowercased()
        }

        static func cookieMatchesArtifact(_ cookie: HTTPCookie, artifact: ArtifactMeta) -> Bool {
            if cookie.path.contains(artifact.artifactId) {
                return true
            }
            if cookie.name.contains(artifact.artifactId) {
                return true
            }
            if let host = URL(string: artifact.distUrl)?.host, cookie.domain.contains(host) {
                return true
            }
            return cookie.domain.contains(artifact.artifactId)
        }
    }
}
