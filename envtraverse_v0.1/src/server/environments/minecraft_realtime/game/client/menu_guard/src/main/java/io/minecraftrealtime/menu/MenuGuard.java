package io.minecraftrealtime.menu;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import net.fabricmc.api.ClientModInitializer;
import net.minecraft.client.gui.screen.DeathScreen;
import net.minecraft.client.gui.screen.GameMenuScreen;

public final class MenuGuard implements ClientModInitializer {
    public interface Guarded {}

    @Override
    public void onInitializeClient() {
        // Load both classes now so required injections are checked before the first input.
        if (!Guarded.class.isAssignableFrom(DeathScreen.class)
                || !Guarded.class.isAssignableFrom(GameMenuScreen.class)) {
            throw new IllegalStateException("Minecraft menu guard mixins did not apply");
        }
        String launchId = System.getenv("ENVTRAVERSE_LAUNCH_ID");
        if (launchId == null || launchId.isBlank()) {
            throw new IllegalStateException("Missing ENVTRAVERSE_LAUNCH_ID");
        }
        try {
            Files.writeString(Path.of("/run/client/menu-guard"), "1 " + launchId);
        } catch (IOException error) {
            throw new UncheckedIOException("Could not signal Minecraft menu guard readiness", error);
        }
    }
}
