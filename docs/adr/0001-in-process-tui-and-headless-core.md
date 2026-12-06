# Run the TUI in-process over a headless editor core

The macOS and Linux TUI calls the Python editor library directly, keeping the default launch single-process. The core owns the editing session and accepts normalized input and commands; the TUI decodes terminal input and draws from the state the core exposes. A future headless adapter will expose Parabola's own API over MessagePack-RPC on a Unix-domain socket, with methods and events designed alongside the first external client.
