package io.minecraftrealtime.observer;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.Arrays;

public final class EventLogTest {
    private static byte[] line(String json) {
        return (json + "\n").getBytes(StandardCharsets.UTF_8);
    }

    public static void main(String[] args) throws Exception {
        Path dir = Path.of(args[0]);
        Path path = dir.resolve("events.jsonl");
        Path saved = dir.resolve("saved");
        var warnings = new ArrayList<String>();
        var events = new EventLog(path, warnings::add);
        String first = "{\"seq\":1,\"name\":\"木\"}";
        String second = "{\"seq\":2,\"name\":\"石\"}";
        String third = "{\"seq\":3}";
        byte[] secondLine = line(second);

        // Simulate a failed append after zero bytes, a partial line, or all bytes.
        for (int n : new int[] {0, secondLine.length - 4, secondLine.length}) {
            events.append(line(first));
            String prefix = Files.readString(path);
            Files.move(path, saved);
            Files.createDirectory(path);
            events.append(secondLine);
            events.append(line(third));
            assert !events.readyForSnapshot() && !events.lostEvents();
            assert warnings.size() == 1 : warnings;
            warnings.clear();
            Files.write(saved, Arrays.copyOf(secondLine, n), StandardOpenOption.APPEND);
            Files.delete(path);
            Files.move(saved, path);
            assert events.readyForSnapshot() && !events.lostEvents();
            assert Files.readString(path).equals(prefix + second + "\n" + third + "\n");
        }

        // Disappearance of previously committed data must be visible to scoring.
        Files.writeString(path, "");
        events.append(line(first));
        assert events.readyForSnapshot() && events.lostEvents();

        // Bound the backlog even if the disk never returns.
        var unavailable = new EventLog(dir.resolve("missing/events.jsonl"), warnings::add);
        byte[] large = line("x".repeat(1024 * 1024));
        for (int i = 0; i < 10; i++) unavailable.append(large);
        assert unavailable.readyForSnapshot() && unavailable.lostEvents();
    }
}
