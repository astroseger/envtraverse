import static org.lwjgl.glfw.GLFW.*;
import static org.lwjgl.glfw.GLFWNativeX11.glfwGetX11Window;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import org.lwjgl.glfw.Callbacks;

/** Report actual LWJGL key callbacks in one X11 window, grouped by F12 releases. */
public class MinecraftGlfwProbe {
    private static int remaining;

    public static void main(String[] args) throws Exception {
        remaining = Integer.parseInt(args[0]);
        glfwInitHint(GLFW_PLATFORM, GLFW_PLATFORM_X11);
        if (!glfwInit()) throw new AssertionError("glfwInit failed");
        String library = System.getProperty("org.lwjgl.glfw.libname");
        if (Files.readAllLines(Path.of("/proc/self/maps")).stream().noneMatch(s -> s.endsWith(" " + library)))
            throw new AssertionError("JVM did not map " + library);

        glfwWindowHint(GLFW_CLIENT_API, GLFW_NO_API);
        long window = glfwCreateWindow(320, 240, "Keyboard test", 0, 0);
        if (window == 0) throw new AssertionError("glfwCreateWindow failed");
        var events = new ArrayList<List<Integer>>();
        glfwSetKeyCallback(window, (win, key, scan, action, mods) -> {
            if (key != GLFW_KEY_F12) {
                events.add(List.of(scan, action));
            } else if (action == GLFW_RELEASE) {
                System.out.println(events);
                events.clear();
                remaining--;
            }
        });
        System.out.println(glfwGetX11Window(window));
        while (remaining > 0) glfwWaitEvents();
        Callbacks.glfwFreeCallbacks(window);
        glfwDestroyWindow(window);
        glfwTerminate();
    }
}
