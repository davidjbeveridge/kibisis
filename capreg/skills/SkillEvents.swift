import Foundation
import CoreServices
import AppKit
import CryptoKit

func normalized(_ path: String) -> String {
    let prefix = "/System/Volumes/Data"
    if path.hasPrefix(prefix + "/") {
        let logical = String(path.dropFirst(prefix.count))
        if FileManager.default.fileExists(atPath: logical) { return logical }
    }
    return path
}

final class Worker {
    let home: String
    let executable: String
    let script: String
    let statusFile: String
    var lastExit: Int32 = 0
    var stream: FSEventStreamRef?
    var pluginRoots: [String] = []
    var registryHashes: [String: String] = [:]
    var configFile: String { home + "/.config/skill-directory/config.json" }
    var registryFiles: [String] { [home + "/.codex/config.toml", home + "/.cache/codex-runtimes/codex-primary-runtime/runtime.json"] }
    func digest(_ path: String) -> String {
        guard let data = FileManager.default.contents(atPath: path) else { return "missing" }
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }
    func loadPluginRoots() {
        guard let data = FileManager.default.contents(atPath: configFile),
              let config = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let roots = config["plugin_roots"] as? [[String: Any]] else { pluginRoots = []; return }
        pluginRoots = roots.flatMap { root -> [String] in
            (root["path"] as? String).map { [$0] } ?? []
        } + roots.flatMap { $0["policy_paths"] as? [String] ?? [] }
    }
    func pluginArea(_ path: String) -> Bool {
        pluginRoots.contains { path == $0 || path.hasPrefix($0 + "/") || $0.hasPrefix(path + "/") }
    }
    var mountObservers: [NSObjectProtocol] = []
    let excluded = Set(["node_modules", ".npm", ".cache", ".git", ".Trash", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"])
    init(_ arguments: [String]) {
        home = arguments[1]; executable = arguments[2]; script = arguments[3]
        statusFile = home + "/.local/state/skill-directory/watcher-status.json"
        loadPluginRoots()
        for path in registryFiles { registryHashes[path] = digest(path) }
    }
    func ignored(_ path: String) -> Bool {
        let parts = path.split(separator: "/").map(String.init)
        // Never sync into sealed application bundles (e.g. Hermes Agent.app):
        // writing there invalidates the code signature and fights the updater.
        if parts.contains(where: { $0.hasSuffix(".app") }) { return true }
        let temporary = URL(fileURLWithPath: NSTemporaryDirectory()).resolvingSymlinksInPath().path
        return parts.contains(where: { (excluded.contains($0) && ($0 != ".cache" || !pluginArea(path))) || $0.hasPrefix("skill-install-") || $0.hasPrefix("skillq-native-capture-") || $0.hasPrefix("skillq-test-") })
            || (path.hasPrefix(temporary + "/") && parts.contains(where: { $0.hasPrefix("skills-") }))
            || path.contains("/Library/Caches/") || path.hasPrefix(home + "/.codex/memories/")
    }
    func root(_ path: String) -> String? {
        if let configured = pluginRoots.first(where: { path == $0 || path.hasPrefix($0 + "/") }) { return configured }
        for marker in ["/.agents/skills", "/.codex/skills", "/.claude/skills", "/.opencode/skills", "/.pi/skills", "/.fx/skills", "/.openclaw/skills", "/.hermes/skills", "/.paperclip/skills"] {
            if let range = path.range(of: marker), range.upperBound == path.endIndex || path[range.upperBound] == "/" {
                return String(path[..<range.upperBound])
            }
        }
        let prefix = home + "/.codex/plugins/cache/"
        if path.hasPrefix(prefix), let range = path.range(of: "/skills", range: path.index(path.startIndex, offsetBy: prefix.count)..<path.endIndex),
           range.upperBound == path.endIndex || path[range.upperBound] == "/" {
            return String(path[..<range.upperBound])
        }
        return nil
    }
    func record() {
        let value: [String: Any] = ["pid": ProcessInfo.processInfo.processIdentifier,
                                    "checked_at": Date().timeIntervalSince1970,
                                    "last_exit": lastExit, "backend": "FSEvents",
                                    "automatic_registration": true, "local_volumes": true]
        if let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted]) {
            try? data.write(to: URL(fileURLWithPath: statusFile), options: .atomic)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: statusFile)
        }
    }
    func apply(_ paths: Set<String>, refreshPlugins: Bool = false) {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: executable)
        task.arguments = [script, "auto-sync", "--source", "watcher", "--cwd", home] + paths.sorted().flatMap { ["--path", $0] } + (refreshPlugins ? ["--refresh-plugins"] : [])
        task.standardOutput = FileHandle.nullDevice; task.standardError = FileHandle.nullDevice
        do { try task.run(); task.waitUntilExit(); lastExit = task.terminationStatus }
        catch { lastExit = 70 }
        record()
    }
    func classify(_ paths: [String], _ flags: UnsafePointer<FSEventStreamEventFlags>) -> (Set<String>, Bool) {
        if paths.map(normalized).contains(configFile) { loadPluginRoots() }
        var candidates = Set<String>()
        var refresh = false
        let cache = home + "/.codex/plugins/cache"

        for (index,raw) in paths.enumerated() {
            let path = normalized(raw)
            if path == configFile { loadPluginRoots(); continue }
            if registryFiles.contains(path) {
                let current = digest(path)
                if registryHashes[path] != current { registryHashes[path] = current; refresh = true }
                continue
            }
            if ignored(path) { continue }
            let directoryArrival = flags[index] & FSEventStreamEventFlags(kFSEventStreamEventFlagItemCreated | kFSEventStreamEventFlagItemRenamed) != 0 && flags[index] & FSEventStreamEventFlags(kFSEventStreamEventFlagItemIsDir) != 0
            let knownVersion = pluginRoots.contains { configured in
                guard configured.hasPrefix(cache + "/") else { return false }
                let base = URL(fileURLWithPath: configured).deletingLastPathComponent().path
                return path == base || path.hasPrefix(base + "/")
            }
            // Our own policy writes must not cause another native refresh.
            if path.hasPrefix(cache + "/") && !knownVersion && (directoryArrival || URL(fileURLWithPath: path).lastPathComponent == "SKILL.md") { refresh = true }
            if let value = root(path) { candidates.insert(value); continue }
            let url = URL(fileURLWithPath: path)
            if url.lastPathComponent == "SKILL.md" { candidates.insert(path); continue }
            if url.lastPathComponent == "openai.yaml" && url.deletingLastPathComponent().lastPathComponent == "agents" {
                candidates.insert(url.deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("SKILL.md").path)
                continue
            }
            // A moved-in skill directory may produce only a directory event.
            // Inspect that directory and its immediate children, never a tree.
            let movedOrCreated = flags[index] & FSEventStreamEventFlags(kFSEventStreamEventFlagItemCreated | kFSEventStreamEventFlagItemRenamed) != 0
            guard movedOrCreated && flags[index] & FSEventStreamEventFlags(kFSEventStreamEventFlagItemIsDir) != 0 else { continue }
            guard let attrs = try? FileManager.default.attributesOfItem(atPath: path),
                  (attrs[.ownerAccountID] as? NSNumber)?.uint32Value == getuid() else { continue }
            // Whole runtime/plugin trees may be replaced without individual
            // SKILL.md events. Reconcile configured descendants and new caches.
            for configured in pluginRoots where configured.hasPrefix(path + "/") && FileManager.default.fileExists(atPath: configured) { candidates.insert(configured) }
            if path.hasPrefix(cache + "/") {
                let nested = url.appendingPathComponent("skills").path
                if FileManager.default.fileExists(atPath: nested) { candidates.insert(nested) }
            }
            var checks = [url.appendingPathComponent("SKILL.md")]
            for directory in [".agents", ".codex", ".claude", ".opencode", ".pi", ".fx", ".openclaw", ".hermes", ".paperclip"] {
                let standard = url.appendingPathComponent(directory + "/skills")
                if FileManager.default.fileExists(atPath: standard.path) { candidates.insert(standard.path) }
            }
            if let children = try? FileManager.default.contentsOfDirectory(at: url, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]), children.count <= 256 {
                checks += children.filter { !ignored($0.path) }.map { $0.appendingPathComponent("SKILL.md") }
            }
            for check in checks where FileManager.default.fileExists(atPath: check.path) { candidates.insert(check.path) }
        }
        return (candidates, refresh)
    }
    func receive(_ paths: [String], _ flags: UnsafePointer<FSEventStreamEventFlags>) {
        let (candidates, refresh) = classify(paths, flags)
        if !candidates.isEmpty || refresh { apply(candidates, refreshPlugins: refresh) }
    }
    func startStream() {
        if let old = stream { FSEventStreamStop(old); FSEventStreamInvalidate(old); FSEventStreamRelease(old) }
        // Root-volume events cover paths outside HOME, including /private/tmp.
        // Add local mounted volumes explicitly; do not traverse their contents.
        var roots = Set(["/"])
        let keys: [URLResourceKey] = [.volumeIsLocalKey, .volumeIsReadOnlyKey]
        for url in FileManager.default.mountedVolumeURLs(includingResourceValuesForKeys: keys, options: []) ?? [] {
            if let values = try? url.resourceValues(forKeys: Set(keys)), values.volumeIsLocal == true, values.volumeIsReadOnly == false { roots.insert(url.path) }
        }
        var context = FSEventStreamContext(version: 0, info: Unmanaged.passUnretained(self).toOpaque(), retain: nil, release: nil, copyDescription: nil)
        let callback: FSEventStreamCallback = { _, info, _, eventPaths, flags, _ in
            guard let info = info else { return }
            let target = Unmanaged<Worker>.fromOpaque(info).takeUnretainedValue()
            target.receive(unsafeBitCast(eventPaths, to: NSArray.self) as! [String], flags)
        }
        let options = FSEventStreamCreateFlags(kFSEventStreamCreateFlagUseCFTypes | kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagWatchRoot)
        guard let fresh = FSEventStreamCreate(kCFAllocatorDefault, callback, &context, roots.sorted() as CFArray, FSEventStreamEventId(kFSEventStreamEventIdSinceNow), 0.15, options) else { exit(70) }
        stream = fresh; FSEventStreamSetDispatchQueue(fresh, DispatchQueue.main)
        guard FSEventStreamStart(fresh) else { exit(70) }
        record()
    }
    func observeMounts() {
        for name in [NSWorkspace.didMountNotification, NSWorkspace.didUnmountNotification] {
            mountObservers.append(NSWorkspace.shared.notificationCenter.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in self?.startStream() })
        }
    }
}
let arguments = CommandLine.arguments
guard arguments.count == 4 || (arguments.count == 6 && arguments[4] == "--classify-events") else { exit(64) }
let worker = Worker(arguments)
if arguments.count == 6 {
    let data = try Data(contentsOf: URL(fileURLWithPath: arguments[5]))
    let events = try JSONSerialization.jsonObject(with: data) as! [[String: String]]
    let paths = events.map { $0["path"]! }
    let flags = events.map { event in
        event["kind"] == "directory" ? FSEventStreamEventFlags(kFSEventStreamEventFlagItemCreated | kFSEventStreamEventFlagItemRenamed | kFSEventStreamEventFlagItemIsDir) : FSEventStreamEventFlags(kFSEventStreamEventFlagItemModified)
    }
    let (pathsToApply, refresh) = flags.withUnsafeBufferPointer { worker.classify(paths, $0.baseAddress!) }
    let result: [String: Any] = ["paths": pathsToApply.sorted(), "refresh_plugins": refresh]
    FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: result))
    exit(0)
}
worker.startStream(); worker.observeMounts(); worker.apply([], refreshPlugins: true)
RunLoop.main.run()
