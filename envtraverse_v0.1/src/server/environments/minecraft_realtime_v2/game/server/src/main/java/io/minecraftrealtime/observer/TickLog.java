package io.minecraftrealtime.observer;

import java.io.BufferedOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.concurrent.locks.LockSupport;
import java.util.function.Consumer;

/** One server-thread producer and one background writer. Only shutdown waits for the writer. */
final class TickLog implements AutoCloseable {
    interface Output {
        OutputStream open() throws IOException;
    }

    // About 100 seconds of headroom at 20 TPS, using 40 KiB of primitive arrays.
    private static final int CAPACITY = 2048;
    private final int[] ticks = new int[CAPACITY];
    private final long[] starts = new long[CAPACITY];
    private final long[] ends = new long[CAPACITY];
    private final long epochMillis = System.currentTimeMillis();
    private final long origin = System.nanoTime();
    private final Consumer<String> warn;
    private final Thread writer;
    private volatile long published;
    private volatile long consumed;
    private volatile boolean stopping;
    private long dropped;

    TickLog(Output output, Consumer<String> warn) {
        this.warn = warn;
        writer = new Thread(() -> write(output), "minecraft-tick-log");
        writer.setDaemon(true);
        writer.start();
    }

    /** Called only by the server thread. No allocation, locking, I/O or writer wakeup. */
    void record(int tick, long start, long end) {
        if (stopping) return;
        long next = published;
        if (next - consumed == CAPACITY) {
            dropped++;
            return;
        }
        int slot = (int) next & (CAPACITY - 1);
        ticks[slot] = tick;
        starts[slot] = start;
        ends[slot] = end;
        published = next + 1; // Publish all three fields together to the reader.
    }

    private void write(Output output) {
        try (var out = new DataOutputStream(new BufferedOutputStream(output.open()))) {
            out.writeBytes("MCTICK01");
            out.writeLong(epochMillis);
            while (true) {
                // Read stopping first so the last batch includes everything published before close().
                boolean last = stopping;
                long limit = published;
                for (long i = consumed; i < limit; i++) {
                    int slot = (int) i & (CAPACITY - 1);
                    out.writeInt(ticks[slot]);
                    out.writeLong(starts[slot] - origin);
                    out.writeLong(ends[slot] - origin);
                }
                consumed = limit; // Slots can now be reused, even if the flush stalls.
                if (last) {
                    out.writeInt(-1);
                    out.writeLong(limit);
                    out.writeLong(dropped);
                    if (dropped != 0) warn.accept("Tick log buffer filled, skipped " + dropped + " ticks");
                    break;
                }
                out.flush();
                LockSupport.parkNanos(1_000_000_000L);
            }
        } catch (IOException | RuntimeException e) {
            stopping = true;
            warn.accept("Tick logging disabled: " + e);
        }
    }

    @Override public void close() {
        stopping = true;
        LockSupport.unpark(writer);
        try {
            writer.join(2000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        if (writer.isAlive()) warn.accept("Tick log still draining at shutdown, file may be incomplete");
    }
}
