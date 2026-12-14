// Captures the audio that macOS apps are playing, without a virtual audio
// device, using Core Audio process taps (macOS 14.2 or later). The apps keep
// playing through the speakers as normal; this just receives a copy.
//
//   mac-app-audio list            print the apps that have audio open, as JSON
//   mac-app-audio capture <id>    write that app's audio to stdout as 48 kHz
//                                 16-bit stereo PCM. <id> comes from `list`,
//                                 or is `system` for everything except Discord.
//
// relay.py compiles and runs this; it is not meant to be used by hand.

import AVFoundation
import AppKit
import CoreAudio

let outputSampleRate = 48000.0
let systemTarget = "system"
// Never capture Discord itself, or the bot would echo the call back into it.
let excludedBundlePrefix = "com.hnc.Discord"

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data("mac-app-audio: \(message)\n".utf8))
    exit(1)
}

// MARK: - Permission

@_silgen_name("responsibility_spawnattrs_setdisclaim")
func responsibility_spawnattrs_setdisclaim(_ attrs: UnsafeMutablePointer<posix_spawnattr_t?>, _ disclaim: Int32) -> Int32

@_silgen_name("_NSGetEnviron")
func currentEnvironment() -> UnsafeMutablePointer<UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>?>

/// macOS asks the "responsible" app for permission to record audio, which for
/// a command-line tool is the terminal it was started from, and terminals do
/// not declare that they record system audio, so the request is silently
/// refused. Restarting in place as our own responsible process makes macOS
/// show the permission prompt for this helper instead.
func becomeResponsibleProcess() {
    let marker = "MAC_APP_AUDIO_DISCLAIMED"
    guard getenv(marker) == nil, let path = Bundle.main.executablePath else { return }
    setenv(marker, "1", 1)
    var attributes: posix_spawnattr_t?
    posix_spawnattr_init(&attributes)
    posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETEXEC))
    _ = responsibility_spawnattrs_setdisclaim(&attributes, 1)
    let argv = CommandLine.arguments.map { strdup($0) } + [nil]
    // With SETEXEC this replaces the process and only returns if it failed,
    // in which case we carry on as we are.
    posix_spawn(nil, path, nil, &attributes, argv, currentEnvironment().pointee)
}

// MARK: - Core Audio properties

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
}

func readValue<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ initial: T) -> T? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<T>.size)
    var value = initial
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(object, &addr, 0, nil, &size, $0)
    }
    return status == noErr ? value : nil
}

func readString(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    guard let value = readValue(object, selector, nil as Unmanaged<CFString>?) else { return nil }
    return value?.takeRetainedValue() as String?
}

func readObjectList(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> [AudioObjectID] {
    var addr = address(selector)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(object, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var items = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &items) == noErr else { return [] }
    return Array(items.prefix(Int(size) / MemoryLayout<AudioObjectID>.size))
}

// MARK: - Finding which app a process belongs to

// Browsers and Electron apps play audio from helper processes. macOS tracks
// which app is "responsible" for each process; this asks it.
@_silgen_name("responsibility_get_pid_responsible_for_pid")
func responsibility_get_pid_responsible_for_pid(_ pid: pid_t) -> pid_t

func parentPID(of pid: pid_t) -> pid_t? {
    var info = kinfo_proc()
    var size = MemoryLayout<kinfo_proc>.size
    var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
    guard sysctl(&mib, UInt32(mib.count), &info, &size, nil, 0) == 0, size > 0 else { return nil }
    return info.kp_eproc.e_ppid
}

func owningApp(of pid: pid_t) -> NSRunningApplication? {
    var candidates = [pid, responsibility_get_pid_responsible_for_pid(pid)]
    var current = pid
    for _ in 0..<8 {
        guard let parent = parentPID(of: current), parent > 1 else { break }
        candidates.append(parent)
        current = parent
    }
    return candidates.lazy
        .filter { $0 > 0 }
        .compactMap { NSRunningApplication(processIdentifier: $0) }
        .first { $0.activationPolicy == .regular }
}

struct AudioProcess {
    let object: AudioObjectID
    let groupID: String
    let name: String
    let isApp: Bool
    let isPlaying: Bool
    let isExcluded: Bool
}

func audioProcesses() -> [AudioProcess] {
    let system = AudioObjectID(kAudioObjectSystemObject)
    return readObjectList(system, kAudioHardwarePropertyProcessObjectList).compactMap { object in
        guard let pid = readValue(object, kAudioProcessPropertyPID, pid_t(0)), pid > 0,
            pid != getpid()
        else { return nil }
        let bundleID = readString(object, kAudioProcessPropertyBundleID) ?? ""
        let playing = (readValue(object, kAudioProcessPropertyIsRunningOutput, UInt32(0)) ?? 0) != 0
        let app = owningApp(of: pid)
        let groupID = app?.bundleIdentifier ?? (bundleID.isEmpty ? "pid:\(pid)" : bundleID)
        return AudioProcess(
            object: object,
            groupID: groupID,
            name: app?.localizedName ?? (bundleID.isEmpty ? "Process \(pid)" : bundleID),
            isApp: app != nil,
            isPlaying: playing,
            isExcluded: groupID.hasPrefix(excludedBundlePrefix) || bundleID.hasPrefix(excludedBundlePrefix))
    }
}

func listApps() {
    var apps: [String: [String: Any]] = [:]
    for process in audioProcesses() where !process.isExcluded && (process.isApp || process.isPlaying) {
        let playing = process.isPlaying || (apps[process.groupID]?["playing"] as? Bool ?? false)
        apps[process.groupID] = ["id": process.groupID, "name": process.name, "playing": playing]
    }
    let sorted = apps.values.sorted {
        ($0["name"] as! String).localizedCaseInsensitiveCompare($1["name"] as! String) == .orderedAscending
    }
    let json = try! JSONSerialization.data(withJSONObject: sorted, options: [.sortedKeys])
    FileHandle.standardOutput.write(json)
}

// MARK: - Capturing

/// One tap on a fixed set of processes, feeding stdout until stopped.
final class TapSession {
    let processes: Set<AudioObjectID>
    private(set) var sampleRate = 0.0
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var deviceID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private let queue = DispatchQueue(label: "mac-app-audio.io", qos: .userInteractive)

    /// `exclude` taps every process except the given ones.
    init(processes: Set<AudioObjectID>, exclude: Bool) throws {
        self.processes = processes
        let ids = Array(processes)
        let tap =
            exclude
            ? CATapDescription(stereoGlobalTapButExcludeProcesses: ids)
            : CATapDescription(stereoMixdownOfProcesses: ids)
        tap.uuid = UUID()
        tap.name = "Discord audio relay"
        tap.isPrivate = true
        tap.muteBehavior = .unmuted
        try check(AudioHardwareCreateProcessTap(tap, &tapID), "create the audio tap")

        guard var format = readValue(tapID, kAudioTapPropertyFormat, AudioStreamBasicDescription()),
            let inputFormat = AVAudioFormat(streamDescription: &format),
            let outputFormat = AVAudioFormat(
                commonFormat: .pcmFormatInt16, sampleRate: outputSampleRate, channels: 2, interleaved: true),
            let converter = AVAudioConverter(from: inputFormat, to: outputFormat)
        else {
            stop()
            throw CaptureError("could not read the tap's audio format")
        }
        sampleRate = format.mSampleRate

        // A tap is read through a private aggregate device that contains it.
        let device: [String: Any] = [
            kAudioAggregateDeviceNameKey: "Discord audio relay",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapListKey: [
                [kAudioSubTapUIDKey: tap.uuid.uuidString, kAudioSubTapDriftCompensationKey: true]
            ],
        ]
        do {
            try check(AudioHardwareCreateAggregateDevice(device as CFDictionary, &deviceID), "create the capture device")
            try check(
                AudioDeviceCreateIOProcIDWithBlock(&procID, deviceID, queue) { _, input, _, _, _ in
                    TapSession.forward(input, inputFormat, converter, outputFormat)
                }, "attach to the capture device")
            try check(AudioDeviceStart(deviceID, procID), "start capturing")
        } catch {
            stop()
            throw error
        }
    }

    /// The tap follows the output device, so its sample rate can change.
    var formatChanged: Bool {
        readValue(tapID, kAudioTapPropertyFormat, AudioStreamBasicDescription())?.mSampleRate != sampleRate
    }

    func stop() {
        if deviceID != kAudioObjectUnknown {
            if let procID {
                AudioDeviceStop(deviceID, procID)
                AudioDeviceDestroyIOProcID(deviceID, procID)
            }
            AudioHardwareDestroyAggregateDevice(deviceID)
        }
        if tapID != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(tapID)
        }
        procID = nil
        deviceID = AudioObjectID(kAudioObjectUnknown)
        tapID = AudioObjectID(kAudioObjectUnknown)
        queue.sync {}  // let an in-flight block finish
    }

    private static func forward(
        _ input: UnsafePointer<AudioBufferList>, _ inputFormat: AVAudioFormat,
        _ converter: AVAudioConverter, _ outputFormat: AVAudioFormat
    ) {
        guard let source = AVAudioPCMBuffer(pcmFormat: inputFormat, bufferListNoCopy: input, deallocator: nil),
            source.frameLength > 0
        else { return }
        let ratio = outputSampleRate / inputFormat.sampleRate
        let capacity = AVAudioFrameCount(Double(source.frameLength) * ratio) + 64
        guard let converted = AVAudioPCMBuffer(pcmFormat: outputFormat, frameCapacity: capacity) else { return }

        var supplied = false
        var error: NSError?
        converter.convert(to: converted, error: &error) { _, status in
            if supplied {
                status.pointee = .noDataNow
                return nil
            }
            supplied = true
            status.pointee = .haveData
            return source
        }
        let buffer = converted.audioBufferList.pointee.mBuffers
        guard converted.frameLength > 0, let data = buffer.mData else { return }
        var remaining = Int(converted.frameLength) * Int(outputFormat.streamDescription.pointee.mBytesPerFrame)
        var cursor = data
        while remaining > 0 {
            let written = write(STDOUT_FILENO, cursor, remaining)
            if written <= 0 { exit(0) }  // the relay went away
            remaining -= written
            cursor += written
        }
    }
}

struct CaptureError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

func check(_ status: OSStatus, _ action: String) throws {
    if status != noErr { throw CaptureError("could not \(action) (Core Audio error \(status))") }
}

/// Captures `target` until killed, following the app as its helper processes
/// come and go and as the output device changes.
func capture(_ target: String) -> Never {
    becomeResponsibleProcess()
    signal(SIGPIPE, SIG_IGN)  // a closed pipe shows up as a failed write instead
    var session: TapSession?
    while true {
        let all = audioProcesses()
        let exclude = target == systemTarget
        let wanted = Set(all.filter { exclude ? $0.isExcluded : $0.groupID == target && !$0.isExcluded }.map(\.object))
        let needed = exclude || !wanted.isEmpty

        if let current = session, !needed || current.processes != wanted || current.formatChanged {
            current.stop()
            session = nil
        }
        if session == nil && needed {
            do {
                session = try TapSession(processes: wanted, exclude: exclude)
            } catch {
                FileHandle.standardError.write(Data("mac-app-audio: \(error)\n".utf8))
            }
        }
        Thread.sleep(forTimeInterval: 2)
        if getppid() == 1 { exit(0) }  // the relay exited without closing us
    }
}

let arguments = CommandLine.arguments.dropFirst()
switch (arguments.first, arguments.dropFirst().first) {
case ("list", nil):
    listApps()
case ("capture", let target?):
    capture(target)
default:
    fail("usage: mac-app-audio list | capture <app id or 'system'>")
}
