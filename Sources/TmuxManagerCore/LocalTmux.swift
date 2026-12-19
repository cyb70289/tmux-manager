import Foundation

/// Local tmux helpers for entries whose host is `localhost` or `127.*.*.*`.
public enum LocalTmux {
    /// Shells that accept POSIX `-lc` and `$@`; anything else falls back to zsh.
    private static let posixShells: Set<String> = ["bash", "zsh", "sh", "ksh", "dash"]

    /// The user's login shell, used to resolve tmux from the normal login PATH and
    /// to give the local tmux client a sane environment.
    public static func loginShell() -> String {
        let candidate = ProcessInfo.processInfo.environment["SHELL"] ?? ""
        if candidate.hasPrefix("/"),
           FileManager.default.isExecutableFile(atPath: candidate),
           posixShells.contains((candidate as NSString).lastPathComponent) {
            return candidate
        }
        return "/bin/zsh"
    }

    /// Absolute path to tmux for a local entry. `configured` is the entry's
    /// `tmux_path` (or `"tmux"` when unset); bare names are looked up through the
    /// login shell so Homebrew's PATH is honored inside a GUI app.
    public static func resolve(configured: String) -> String? {
        let value = configured.trimmingCharacters(in: .whitespacesAndNewlines)
        let name = value.isEmpty ? "tmux" : value
        if name.contains("/") {
            return FileManager.default.isExecutableFile(atPath: name) ? name : nil
        }
        let lookup = Shell.run(loginShell(),
                               ["-lc", "command -v -- \"$1\"", "tmux-manager", name],
                               timeout: 5)
        if lookup.status == 0 {
            let lines = lookup.stdout
                .split(separator: "\n")
                .map { $0.trimmingCharacters(in: .whitespaces) }
                .filter { !$0.isEmpty }
            if let last = lines.last, last.hasPrefix("/"),
               FileManager.default.isExecutableFile(atPath: last) {
                return last
            }
        }
        for dir in ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"] {
            let candidate = "\(dir)/\(name)"
            if FileManager.default.isExecutableFile(atPath: candidate) {
                return candidate
            }
        }
        return nil
    }

    /// Arguments for `/usr/bin/env` so tmux ignores any inherited outer tmux socket.
    public static func commandArguments(_ tmuxPath: String, _ arguments: [String]) -> [String] {
        ["-u", "TMUX", "-u", "TMUX_PANE", tmuxPath] + arguments
    }

    /// Local counterpart of `SSHProbe.check`: verifies tmux on this Mac without ssh.
    public static func probe(configuredPath: String, timeout: TimeInterval) -> ProbeResult {
        guard let tmux = resolve(configured: configuredPath) else {
            return ProbeResult(kind: .tmuxMissing, isLocal: true)
        }
        let result = Shell.run("/usr/bin/env", commandArguments(tmux, ["-V"]), timeout: timeout)
        let text = result.combined
        if result.timedOut {
            return ProbeResult(kind: .failed("timed out after \(Int(timeout))s"), isLocal: true)
        }
        if result.status == 0 {
            let version = text.split(separator: "\n").first.map(String.init) ?? "tmux"
            return ProbeResult(kind: .ok(version: version), isLocal: true)
        }
        return ProbeResult(kind: .failed(text.isEmpty ? "tmux exited with status \(result.status)" : text),
                           isLocal: true)
    }
}
