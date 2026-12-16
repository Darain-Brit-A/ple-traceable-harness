"""Entry point: serves harness.solve over the kit's WebSocket protocol."""

import harness
import taskbridge

if __name__ == "__main__":
  taskbridge.run(harness.solve)
