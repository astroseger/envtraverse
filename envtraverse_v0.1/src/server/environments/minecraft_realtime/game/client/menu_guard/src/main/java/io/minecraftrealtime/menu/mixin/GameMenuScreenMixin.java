package io.minecraftrealtime.menu.mixin;

import io.minecraftrealtime.menu.MenuGuard;
import net.minecraft.client.gui.screen.GameMenuScreen;
import net.minecraft.client.gui.screen.Screen;
import net.minecraft.client.gui.widget.ButtonWidget;
import net.minecraft.text.Text;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(GameMenuScreen.class)
abstract class GameMenuScreenMixin extends Screen implements MenuGuard.Guarded {
    @Shadow private ButtonWidget exitButton;

    private GameMenuScreenMixin(Text title) {
        super(title);
    }

    @Inject(method = "init()V", at = @At("TAIL"))
    private void removeExitButton(CallbackInfo ci) {
        if (exitButton == null) return;
        if (getFocused() == exitButton) setFocused(null);
        remove(exitButton);
        exitButton = null;
    }

    @Inject(method = "disconnect()V", at = @At("HEAD"), cancellable = true)
    private void blockDisconnect(CallbackInfo ci) {
        ci.cancel();
    }
}
