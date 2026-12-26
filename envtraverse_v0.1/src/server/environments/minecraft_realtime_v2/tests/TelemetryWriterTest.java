package io.minecraftrealtime.observer;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;

/** Drive the actual writer, holding a write open until the producer has finished. */
public final class TelemetryWriterTest {
    private record Publication(String snapshot, boolean lostEvents, String eventLog) {}

    private static String event(int n) { return "{\"seq\":" + n + "}"; }
    private static String state(int n) { return "{\"tick\":" + n + ",\"telemetry_error\":false}"; }

    private static void await(BooleanSupplier done) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (!done.getAsBoolean()) {
            if (System.nanoTime() >= deadline) throw new AssertionError("Writer made no progress");
            Thread.sleep(1);
        }
    }

    private static void block(CountDownLatch release) throws IOException {
        try {
            if (!release.await(8, TimeUnit.SECONDS)) throw new IOException("Writer blocked its producer");
        } catch (InterruptedException e) {
            throw new IOException(e);
        }
    }

    private static void blockedWrite(Path dir) throws Exception {
        Path events = dir.resolve("events.jsonl");
        var warnings = new LinkedBlockingQueue<String>();
        var entered = new LinkedBlockingQueue<Thread>();
        var release = new CountDownLatch(1);
        var states = new LinkedBlockingQueue<Publication>();
        var expected = new StringBuilder();
        try (var writer = new TelemetryWriter(dir, warnings::add, (json, lost) -> {
            if (json.equals(state(0))) {
                entered.add(Thread.currentThread());
                block(release);
            }
            // Observe the log at the instant each snapshot becomes visible.
            states.add(new Publication(json, lost, Files.exists(events) ? Files.readString(events) : ""));
        })) {
            writer.snapshot(state(0));
            Thread worker = entered.poll(5, TimeUnit.SECONDS);
            assert worker != null && worker != Thread.currentThread();
            try {
                for (int i = 1; i <= 100; i++) {
                    writer.event(event(i));
                    writer.snapshot(state(i));
                    expected.append(event(i)).append('\n');
                }
                assert !Files.exists(events) && states.isEmpty();
            } finally {
                release.countDown();
            }
            assert new Publication(state(0), false, "").equals(states.poll(5, TimeUnit.SECONDS));
            assert new Publication(state(100), false, expected.toString()).equals(states.poll(5, TimeUnit.SECONDS));

            // No periodic polling. A lone event must wake the idle writer.
            await(() -> worker.getState() == Thread.State.WAITING);
            writer.event(event(101));
            expected.append(event(101)).append('\n');
            await(() -> events.toFile().length() == expected.length());
        }
        assert Files.readString(events).contentEquals(expected);
        assert states.isEmpty() && warnings.isEmpty() : warnings;
    }

    private static void retry(Path dir) throws Exception {
        Path events = Files.createDirectory(dir.resolve("events.jsonl"));
        Path pending = Files.createDirectory(dir.resolve("state.json.tmp"));
        Path snapshot = dir.resolve("state.json");
        var warnings = new LinkedBlockingQueue<String>();
        var failedSnapshot = new CountDownLatch(1);
        try (var writer = new TelemetryWriter(dir, warnings::add, (json, lost) -> {
            if (lost) throw new AssertionError("Temporary write failure reported as event loss");
            try {
                TelemetryWriter.writeSnapshot(dir, json);
            } catch (IOException e) {
                failedSnapshot.countDown();
                throw e;
            }
        })) {
            writer.event(event(1));
            writer.snapshot(state(1));
            assert warnings.poll(5, TimeUnit.SECONDS) != null;
            writer.event(event(2));
            writer.snapshot(state(2));
            assert failedSnapshot.getCount() == 1;
            Files.delete(events);
            // Both failures must recover even without additional submissions.
            assert failedSnapshot.await(5, TimeUnit.SECONDS);
            assert Files.readString(events).equals(event(1) + "\n" + event(2) + "\n");
            assert !Files.exists(snapshot);
            Files.delete(pending);
            await(() -> Files.exists(snapshot));
            assert Files.readString(snapshot).equals(state(2) + "\n");
            writer.event(event(3));
            writer.snapshot(state(3));
        }
        // Healthy close drains the final outstanding event and snapshot.
        assert Files.readString(events).equals(event(1) + "\n" + event(2) + "\n" + event(3) + "\n");
        assert Files.readString(snapshot).equals(state(3) + "\n");
        assert !Files.exists(pending);
    }

    private static void overflow(Path dir) throws Exception {
        var warnings = new LinkedBlockingQueue<String>();
        var losses = new LinkedBlockingQueue<Boolean>();
        try (var writer = new TelemetryWriter(dir, warnings::add, (json, lost) -> losses.add(lost))) {
            writer.event("x".repeat(EventLog.MAX_PENDING_BYTES));
            assert warnings.poll(5, TimeUnit.SECONDS) != null;
            writer.snapshot(state(1));
        }
        assert Boolean.TRUE.equals(losses.poll());
    }

    private static void stalledClose(Path dir) throws Exception {
        var warnings = new LinkedBlockingQueue<String>();
        var entered = new LinkedBlockingQueue<Thread>();
        var release = new CountDownLatch(1);
        var writer = new TelemetryWriter(dir, warnings::add, (json, lost) -> {
            entered.add(Thread.currentThread());
            block(release);
        });
        writer.snapshot(state(0));
        Thread worker = entered.poll(5, TimeUnit.SECONDS);
        assert worker != null && worker.isDaemon();
        try {
            writer.close();
            assert worker.isAlive() && !warnings.isEmpty() : warnings;
        } finally {
            release.countDown();
        }
        worker.join(5000);
        assert !worker.isAlive();
    }

    public static void main(String[] args) throws Exception {
        Path dir = Path.of(args[0]);
        blockedWrite(Files.createDirectory(dir.resolve("blocked")));
        retry(Files.createDirectory(dir.resolve("retry")));
        overflow(Files.createDirectory(dir.resolve("overflow")));
        stalledClose(Files.createDirectory(dir.resolve("close")));
    }
}
