package io.minecraftrealtime.menu.mixin;

import io.minecraftrealtime.menu.MenuGuard;
import java.util.List;
import net.minecraft.client.gui.screen.DeathScreen;
import net.minecraft.client.gui.screen.Screen;
import net.minecraft.client.gui.widget.ButtonWidget;
import net.minecraft.text.Text;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(DeathScreen.class)
abstract class DeathScreenMixin extends Screen implements MenuGuard.Guarded {
    @Shadow @Final private List<ButtonWidget> buttons;
    @Shadow private ButtonWidget titleScreenButton;

    private DeathScreenMixin(Text title) {
        super(title);
    }

    @Inject(method = "init()V", at = @At("TAIL"))
    private void removeTitleScreenButton(CallbackInfo ci) {
        if (titleScreenButton == null) return;
        if (getFocused() == titleScreenButton) setFocused(null);
        remove(titleScreenButton);
        // DeathScreen enables its own button list after 20 ticks. Leave Respawn in it.
        buttons.remove(titleScreenButton);
        titleScreenButton = null;
    }

    @Inject(method = {"onTitleScreenButtonClicked()V", "quitLevel()V"},
            at = @At("HEAD"), cancellable = true, require = 2)
    private void blockExit(CallbackInfo ci) {
        ci.cancel();
    }
}
