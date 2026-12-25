package io.minecraftrealtime.observer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Exercise the production writer without Minecraft, then decode its output in pytest. */
public final class TickLogTest {
    public static void main(String[] args) throws Exception {
        Path dir = Path.of(args[0]);
        var warnings = new ArrayList<String>();
        try (var log = new TickLog(() -> Files.newOutputStream(dir.resolve("normal.bin")), warnings::add)) {
            long t = System.nanoTime();
            log.record(41, t, t + 2_000_000);
            log.record(42, t + 50_000_000, t + 130_000_000);
            log.record(43, t + 130_000_000, t + 131_000_000);
        }
        assert warnings.isEmpty() : warnings;

        // A blocked file open must leave the producer free to submit twice the buffer capacity.
        var release = new CountDownLatch(1);
        var flushed = new CountDownLatch(1);
        var bytes = new ByteArrayOutputStream() {
            @Override public void flush() { flushed.countDown(); }
        };
        try (var log = new TickLog(() -> {
            try {
                if (!release.await(5, TimeUnit.SECONDS)) throw new IOException("Producer blocked");
            } catch (InterruptedException e) {
                throw new IOException(e);
            }
            return bytes;
        }, warnings::add)) {
            long t = System.nanoTime();
            for (int i = 1; i <= 4096; i++) log.record(i, t + i, t + i + 1);
            release.countDown();
            if (!flushed.await(5, TimeUnit.SECONDS)) throw new AssertionError("No periodic write");
            log.record(4097, t + 4097, t + 4098);
        }
        assert warnings.size() == 1 && warnings.get(0).contains("2048") : warnings;
        Files.write(dir.resolve("overflow.bin"), bytes.toByteArray());

        warnings.clear();
        try (var log = new TickLog(() -> { throw new IOException("Disk unavailable"); }, warnings::add)) {
            log.record(1, System.nanoTime(), System.nanoTime());
        }
        assert warnings.size() == 1 && warnings.get(0).contains("Disk unavailable") : warnings;

        warnings.clear();
        var failed = new CountDownLatch(1);
        try (var log = new TickLog(() -> new OutputStream() {
            @Override public void write(int value) throws IOException { throw new IOException("Disk full"); }
        }, warning -> {
            warnings.add(warning);
            failed.countDown();
        })) {
            log.record(1, System.nanoTime(), System.nanoTime());
            if (!failed.await(5, TimeUnit.SECONDS)) throw new AssertionError("No write error reported");
            log.record(2, System.nanoTime(), System.nanoTime());
        }
        assert warnings.size() == 1 && warnings.get(0).contains("Disk full") : warnings;
    }
}
