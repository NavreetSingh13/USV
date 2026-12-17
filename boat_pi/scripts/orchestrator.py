"""
Hierarchical Context-Aware Edge Intelligence Orchestrator
Dynamic AI model selection for resource-constrained IoT systems.

Run the viva simulation:
    python edge_orchestrator.py

Optional real YOLO inference:
    pip install ultralytics
    python edge_orchestrator.py --real-model --image sample.jpg

Battery policy: >=90% YOLOv8x; >=60% YOLOv8m; below 60% YOLOv8n.
Battery values are simulated; this program is not connected to a physical BMS.
"""
import argparse
import time
from dataclasses import dataclass

try:
    from ultralytics import YOLO
    ULTRALYTICS_AVAILABLE = True
except ImportError:
    YOLO = None
    ULTRALYTICS_AVAILABLE = False


@dataclass
class DeviceContext:
    battery_percent: float
    platform: str = "UAV / USV edge computer"


@dataclass
class ModelProfile:
    name: str
    weights: str
    role: str


MODEL_REGISTRY = {
    "LARGE": ModelProfile("YOLOv8x", "yolov8x.pt", "High-compute model"),
    "MEDIUM": ModelProfile("YOLOv8m", "yolov8m.pt", "Balanced model"),
    "LIGHT": ModelProfile("YOLOv8n", "yolov8n.pt", "Lightweight model"),
}


class ContextMonitor:
    """Layer 1: reads device context (battery is simulated for this demo)."""
    def read_context(self, battery_percent: float) -> DeviceContext:
        return DeviceContext(max(0.0, min(100.0, battery_percent)))


class HierarchicalPolicyEngine:
    """Layer 2: maps available battery to an appropriate model tier."""
    def select_model(self, context: DeviceContext) -> ModelProfile:
        if context.battery_percent >= 90:
            return MODEL_REGISTRY["LARGE"]
        if context.battery_percent >= 60:
            return MODEL_REGISTRY["MEDIUM"]
        return MODEL_REGISTRY["LIGHT"]


class EdgeModelManager:
    """Layer 3: manages model activation and reuses a loaded model."""
    def __init__(self, real_model: bool = False):
        self.real_model = real_model
        self.model = None
        self.loaded_weights = None

    def activate(self, profile: ModelProfile):
        print(f"[MODEL MANAGER] Selected: {profile.name} ({profile.role})")
        print(f"[MODEL MANAGER] Weights: {profile.weights}")

        if not self.real_model:
            print("[MODEL MANAGER] Viva simulation: model switch represented.")
            return

        if not ULTRALYTICS_AVAILABLE:
            raise RuntimeError("Install the model library first: pip install ultralytics")

        if self.loaded_weights != profile.weights:
            print(f"[MODEL MANAGER] Loading {profile.weights}...")
            self.model = YOLO(profile.weights)
            self.loaded_weights = profile.weights
        else:
            print("[MODEL MANAGER] Reusing loaded model.")

    def infer(self, image_path: str):
        if self.model is None:
            print("[INFERENCE] No real model loaded; inference skipped.")
            return
        results = self.model.predict(source=image_path, verbose=False)
        count = sum(len(result.boxes) for result in results)
        print(f"[INFERENCE] Detection completed. Objects detected: {count}")


class EdgeIntelligenceOrchestrator:
    """Layer 4: coordinates context, policy, model selection and inference."""
    def __init__(self, real_model=False):
        self.monitor = ContextMonitor()
        self.policy = HierarchicalPolicyEngine()
        self.models = EdgeModelManager(real_model)

    def startup(self):
        print("=" * 66)
        print("HIERARCHICAL CONTEXT-AWARE EDGE INTELLIGENCE ORCHESTRATOR")
        print("Dynamic AI Model Selection for Resource-Constrained IoT Systems")
        print("=" * 66)
        print("[STARTUP] Context Monitor            : ONLINE")
        print("[STARTUP] Hierarchical Policy Engine : ONLINE")
        print("[STARTUP] Model Registry              : ONLINE")
        print("[STARTUP] Edge Model Manager          : ONLINE")
        print("[STARTUP] Orchestrator                : READY")

    def update(self, battery_percent: float, image_path: str | None = None):
        print("\n" + "-" * 66)
        print(f"[CONTEXT] Battery level: {battery_percent:.1f}%")

        context = self.monitor.read_context(battery_percent)
        selected = self.policy.select_model(context)
        print("[POLICY] Resource-aware model selection completed.")
        self.models.activate(selected)

        if image_path:
            self.models.infer(image_path)

        print("[ORCHESTRATOR] Configuration applied.")

    def viva_demo(self):
        self.startup()
        print("\n[VIVA DEMO] Demonstrating battery-aware model adaptation...")
        for battery in (100, 70, 40):
            self.update(battery)
            time.sleep(0.5)

        print("\n" + "=" * 66)
        print("DEMONSTRATION SUMMARY")
        print("100% battery -> YOLOv8x (Large)")
        print(" 70% battery -> YOLOv8m (Medium)")
        print(" 40% battery -> YOLOv8n (Lightweight)")
        print("=" * 66)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-model", action="store_true",
                        help="Load actual YOLO model weights.")
    parser.add_argument("--image", type=str, default=None,
                        help="Image path for optional real detection.")
    parser.add_argument("--battery", type=float, default=None,
                        help="Run one battery scenario instead of the 100/70/40 demo.")
    args = parser.parse_args()

    app = EdgeIntelligenceOrchestrator(real_model=args.real_model)
    if args.battery is None:
        app.viva_demo()
    else:
        app.startup()
        app.update(args.battery, args.image)


if __name__ == "__main__":
    main()
