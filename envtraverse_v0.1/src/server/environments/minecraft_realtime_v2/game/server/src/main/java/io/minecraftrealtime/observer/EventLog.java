package io.minecraftrealtime.observer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.channels.Channels;
import java.nio.channels.FileChannel;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.function.Consumer;

/** Used only by the telemetry writer. Retain uncommitted events across transient I/O errors. */
final class EventLog {
    static final int MAX_PENDING_BYTES = 8 * 1024 * 1024;
    private final Path path;
    private final Consumer<String> warn;
    private final ByteArrayOutputStream pending = new ByteArrayOutputStream();
    private long committed = -1;
    private boolean retrying, lost;

    EventLog(Path path, Consumer<String> warn) {
        this.path = path;
        this.warn = warn;
    }

    boolean lostEvents() { return lost; }

    /** On a failed write, retry with readyForSnapshot() instead of appending the same line twice. */
    boolean append(byte[] line) {
        if (lost) return true;
        if (line.length > MAX_PENDING_BYTES - pending.size()) {
            lost = true;
            warn.accept("Evaluation event buffer exhausted, scoring events lost");
            return true;
        }
        pending.writeBytes(line);
        return !retrying && readyForSnapshot();
    }

    /** Defer the snapshot while retrying. Permanent loss must reach the evaluator. */
    boolean readyForSnapshot() {
        if (lost || pending.size() == 0) return true;
        try (var file = FileChannel.open(path, StandardOpenOption.CREATE, StandardOpenOption.WRITE)) {
            long size = file.size();
            if (committed < 0) committed = size;
            if (size < committed || size > committed + pending.size()) {
                lost = true;
                warn.accept("Evaluation event file changed unexpectedly, cannot recover the stream");
                return true;
            }
            // A failed write or close may have placed part or all of these bytes on disk.
            // Rewrite the same bytes in place so readers never see a truncated prefix.
            file.position(committed);
            pending.writeTo(Channels.newOutputStream(file));
        } catch (IOException e) {
            if (!retrying) warn.accept("Cannot write evaluation events, will retry before next snapshot: " + e);
            retrying = true;
            return false;
        }
        committed += pending.size();
        pending.reset();
        retrying = false;
        return true;
    }
}
