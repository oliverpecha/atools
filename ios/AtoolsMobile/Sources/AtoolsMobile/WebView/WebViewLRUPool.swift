import Foundation
import SwiftUI
import WebKit

@MainActor
public final class WebViewLRUPool: ObservableObject {
    public static let maxLiveWebViews = 2
    public static let memoryWarningLiveLimit = 1

    @Published public private(set) var thumbnailPNG: [String: Data] = [:]
    @Published public private(set) var liveArtifactIds: [String] = []

    private var liveViews: [String: WKWebView] = [:]
    private var lruOrder: [String] = []
    private var liveLimit: Int = WebViewLRUPool.maxLiveWebViews
    private var memoryObserver: NSObjectProtocol?

    public init() {
        memoryObserver = NotificationCenter.default.addObserver(
            forName: UIApplication.didReceiveMemoryWarningNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.flushForMemoryWarning()
            }
        }
    }

    deinit {
        if let memoryObserver {
            NotificationCenter.default.removeObserver(memoryObserver)
        }
    }

    public var liveCount: Int { liveViews.count }

    public func acquire(for artifact: ArtifactMeta) -> WKWebView {
        if let existing = liveViews[artifact.artifactId] {
            touch(artifact.artifactId)
            return existing
        }
        let webView = Self.makeLockedWebView()
        liveViews[artifact.artifactId] = webView
        touch(artifact.artifactId)
        evictIfNeeded()
        publishLiveIds()
        return webView
    }

    public func release(_ artifactId: String) {
        evict(artifactId, captureThumbnail: true)
        publishLiveIds()
    }

    public func flushForMemoryWarning() {
        liveLimit = WebViewLRUPool.memoryWarningLiveLimit
        evictIfNeeded()
        publishLiveIds()
    }

    public func restoreDefaultLimit() {
        liveLimit = WebViewLRUPool.maxLiveWebViews
    }

    public static func makeLockedWebView() -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = WKWebsiteDataStore.nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.allowsInlineMediaPlayback = false
        configuration.mediaTypesRequiringUserActionForPlayback = .all
        configuration.suppressesIncrementalRendering = false
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.allowsBackForwardNavigationGestures = false
        webView.allowsLinkPreview = false
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        return webView
    }

    private func touch(_ artifactId: String) {
        lruOrder.removeAll { $0 == artifactId }
        lruOrder.append(artifactId)
    }

    private func evictIfNeeded() {
        while liveViews.count > liveLimit, let oldest = lruOrder.first {
            evict(oldest, captureThumbnail: true)
        }
    }

    private func evict(_ artifactId: String, captureThumbnail: Bool) {
        guard let webView = liveViews.removeValue(forKey: artifactId) else {
            lruOrder.removeAll { $0 == artifactId }
            return
        }
        lruOrder.removeAll { $0 == artifactId }
        webView.stopLoading()
        webView.navigationDelegate = nil
        webView.uiDelegate = nil
        if captureThumbnail {
            webView.takeSnapshot(with: nil) { [weak self] image, _ in
                guard let image, let data = image.pngData() else { return }
                Task { @MainActor in
                    self?.thumbnailPNG[artifactId] = data
                }
            }
        }
    }

    private func publishLiveIds() {
        liveArtifactIds = lruOrder
    }
}
