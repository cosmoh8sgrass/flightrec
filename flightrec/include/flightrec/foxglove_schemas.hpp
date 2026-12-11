#pragma once

// Official Foxglove Studio JSON Schemas (compatible out-of-the-box with Foxglove
// Studio 3D, Plot, State Transitions, and Log panels — zero Protobuf codegen).

namespace flightrec::schemas {

inline constexpr const char* kFoxglovePoseInFrameName = "foxglove.PoseInFrame";
inline constexpr const char* kFoxglovePoseInFrameJson = R"({
  "title": "foxglove.PoseInFrame",
  "type": "object",
  "properties": {
    "timestamp": {
      "type": "object",
      "properties": {
        "sec": { "type": "integer" },
        "nsec": { "type": "integer" }
      }
    },
    "frame_id": { "type": "string" },
    "pose": {
      "type": "object",
      "properties": {
        "position": {
          "type": "object",
          "properties": {
            "x": { "type": "number" },
            "y": { "type": "number" },
            "z": { "type": "number" }
          }
        },
        "orientation": {
          "type": "object",
          "properties": {
            "x": { "type": "number" },
            "y": { "type": "number" },
            "z": { "type": "number" },
            "w": { "type": "number" }
          }
        }
      }
    }
  }
})";

inline constexpr const char* kFoxgloveFrameTransformName = "foxglove.FrameTransform";
inline constexpr const char* kFoxgloveFrameTransformJson = R"({
  "title": "foxglove.FrameTransform",
  "type": "object",
  "properties": {
    "timestamp": {
      "type": "object",
      "properties": {
        "sec": { "type": "integer" },
        "nsec": { "type": "integer" }
      }
    },
    "parent_frame_id": { "type": "string" },
    "child_frame_id": { "type": "string" },
    "translation": {
      "type": "object",
      "properties": {
        "x": { "type": "number" },
        "y": { "type": "number" },
        "z": { "type": "number" }
      }
    },
    "rotation": {
      "type": "object",
      "properties": {
        "x": { "type": "number" },
        "y": { "type": "number" },
        "z": { "type": "number" },
        "w": { "type": "number" }
      }
    }
  }
})";

inline constexpr const char* kFoxgloveSceneUpdateName = "foxglove.SceneUpdate";
inline constexpr const char* kFoxgloveSceneUpdateJson = R"({
  "title": "foxglove.SceneUpdate",
  "type": "object",
  "properties": {
    "deletions": { "type": "array", "items": { "type": "object" } },
    "entities": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "timestamp": { "type": "object" },
          "frame_id": { "type": "string" },
          "id": { "type": "string" },
          "lifetime": { "type": "object" },
          "frame_locked": { "type": "boolean" },
          "metadata": { "type": "array", "items": { "type": "object" } },
          "arrows": { "type": "array", "items": { "type": "object" } },
          "cubes": { "type": "array", "items": { "type": "object" } },
          "spheres": { "type": "array", "items": { "type": "object" } },
          "cylinders": { "type": "array", "items": { "type": "object" } },
          "lines": { "type": "array", "items": { "type": "object" } },
          "triangles": { "type": "array", "items": { "type": "object" } },
          "texts": { "type": "array", "items": { "type": "object" } },
          "models": { "type": "array", "items": { "type": "object" } }
        }
      }
    }
  }
})";

inline constexpr const char* kFoxgloveLogName = "foxglove.Log";
inline constexpr const char* kFoxgloveLogJson = R"({
  "title": "foxglove.Log",
  "type": "object",
  "properties": {
    "timestamp": {
      "type": "object",
      "properties": {
        "sec": { "type": "integer" },
        "nsec": { "type": "integer" }
      }
    },
    "level": { "type": "integer" },
    "message": { "type": "string" },
    "name": { "type": "string" },
    "file": { "type": "string" },
    "line": { "type": "integer" }
  }
})";

inline constexpr const char* kVehicleTelemetryName = "qnx.VehicleTelemetry";
inline constexpr const char* kVehicleTelemetryJson = R"({
  "title": "qnx.VehicleTelemetry",
  "type": "object",
  "properties": {
    "timestamp_ns": { "type": "integer" },
    "x_m": { "type": "number" },
    "y_m": { "type": "number" },
    "heading_rad": { "type": "number" },
    "speed_mps": { "type": "number" },
    "ai_cmd_speed_mps": { "type": "number" },
    "safe_cmd_speed_mps": { "type": "number" },
    "steering_rad": { "type": "number" },
    "ai_latency_ms": { "type": "number" },
    "safety_mode": { "type": "string" },
    "envelope_clamped": { "type": "boolean" },
    "nearest_obstacle_m": { "type": "number" },
    "loop_jitter_us": { "type": "integer" },
    "log_cost_us": { "type": "integer" },
    "loop_overruns": { "type": "integer" },
    "blackbox_gaps": { "type": "integer" },
    "blackbox_unrecorded_ticks": { "type": "integer" }
  }
})";

inline constexpr const char* kFaultEventName = "qnx.FaultEvent";
inline constexpr const char* kFaultEventJson = R"({
  "title": "qnx.FaultEvent",
  "type": "object",
  "properties": {
    "timestamp_ns": { "type": "integer" },
    "fault_kind": { "type": "string" },
    "severity": { "type": "integer" },
    "source": { "type": "string" },
    "pid": { "type": "integer" },
    "reason": { "type": "string" },
    "snapshot_path": { "type": "string" }
  }
})";

inline constexpr const char* kPlannerCommandName = "qnx.PlannerCommand";
inline constexpr const char* kPlannerCommandJson = R"({
  "title": "qnx.PlannerCommand",
  "type": "object",
  "properties": {
    "timestamp_ns": { "type": "integer" },
    "seq": { "type": "integer" },
    "target_speed_mps": { "type": "number" },
    "target_steering_rad": { "type": "number" },
    "confidence": { "type": "number" },
    "mode": { "type": "string" }
  }
})";

}  // namespace flightrec::schemas
