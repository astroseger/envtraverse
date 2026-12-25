package io.minecraftrealtime.observer;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayDeque;
import java.util.function.Consumer;

/** One ordered event stream and a replaceable snapshot. Never hold the handoff lock during I/O. */
final class TelemetryWriter implements AutoCloseable {
    interface SnapshotOutput {
        void write(String json, boolean lostEvents) throws IOException;
    }

    private final EventLog log;
    private final Consumer<String> warn;
    private final SnapshotOutput output;
    private final Thread worker;
    private final ArrayDeque<byte[]> events = new ArrayDeque<>();
    private int pendingBytes;
    private String latest;
    private volatile boolean overflow, stopping;
    private long drainDeadline;

    TelemetryWriter(Path directory, Consumer<String> warn, SnapshotOutput output) {
        this.log = new EventLog(directory.resolve("events.jsonl"), warn);
        this.warn = warn;
        this.output = output;
        worker = new Thread(this::run, "minecraft-telemetry");
        worker.setDaemon(true);
        worker.start();
    }

    void event(String json) {
        byte[] line = (json + "\n").getBytes(StandardCharsets.UTF_8);
        synchronized (this) {
            if (stopping || overflow) return;
            if (line.length > EventLog.MAX_PENDING_BYTES - pendingBytes) {
                overflow = true;
            } else {
                events.addLast(line);
                pendingBytes += line.length;
            }
            notifyAll();
        }
    }

    synchronized void snapshot(String json) {
        if (stopping) return;
        latest = json;
        notifyAll();
    }

    private void run() {
        boolean snapshotFailed = false, reportedOverflow = false;
        try {
            while (true) {
                byte[] line;
                String snapshot;
                synchronized (this) {
                    while (events.isEmpty() && latest == null && !(overflow && !reportedOverflow)) {
                        if (stopping) return;
                        wait();
                    }
                    // Publish a snapshot only after committing its preceding events.
                    line = events.pollFirst();
                    snapshot = latest;
                    if (line == null) latest = null;
                }
                if (overflow && !reportedOverflow) {
                    warn.accept("Evaluation event buffer exhausted, scoring events lost");
                    reportedOverflow = true;
                    if (line == null && snapshot == null) continue;
                }
                if (line != null) {
                    // EventLog retries at the committed offset even after a partial write.
                    boolean done = log.append(line);
                    while (!done) {
                        if (!waitToRetry()) return;
                        done = log.readyForSnapshot();
                    }
                    synchronized (this) { pendingBytes -= line.length; }
                    continue;
                }
                try {
                    output.write(snapshot, overflow || log.lostEvents());
                    snapshotFailed = false;
                } catch (IOException e) {
                    if (!snapshotFailed) warn.accept("Cannot publish snapshot, will retry: " + e);
                    snapshotFailed = true;
                    synchronized (this) {
                        if (latest == null) latest = snapshot;
                    }
                    if (!waitToRetry()) return;
                }
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            warn.accept("Telemetry writer interrupted");
        }
    }

    private boolean waitToRetry() throws InterruptedException {
        if (stopping && System.nanoTime() - drainDeadline >= 0) {
            warn.accept("Could not drain pending telemetry at shutdown");
            return false;
        }
        Thread.sleep(250);
        return true;
    }

    static void writeSnapshot(Path directory, String json) throws IOException {
        Path pending = directory.resolve("state.json.tmp");
        Path target = directory.resolve("state.json");
        Files.writeString(pending, json + "\n", StandardCharsets.UTF_8);
        try {
            Files.move(pending, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(pending, target, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    @Override public void close() {
        synchronized (this) {
            if (stopping) return;
            drainDeadline = System.nanoTime() + 1_500_000_000L;
            stopping = true;
            notifyAll();
        }
        try {
            worker.join(2000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        if (worker.isAlive()) warn.accept("Telemetry still draining at shutdown, files may be incomplete");
    }
}
