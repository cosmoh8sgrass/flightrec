#ifndef FLIGHTREC_PROTOCOL_H
#define FLIGHTREC_PROTOCOL_H

#include <stdint.h>

#if defined(__QNX__) || defined(__QNXNTO__)
#include <devctl.h>
#include <sys/dcmd_misc.h>
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define FLIGHTREC_DEVICE_PATH       "/dev/flightrec"
#define FLIGHTREC_POSIX_SOCK_PATH   "/tmp/flightrec.sock"
#define FLIGHTREC_MSG_MAGIC         0x46524543u /* 'FREC' */
#define FLIGHTREC_WIRE_VERSION      1u

#define FLIGHTREC_MAX_NAME_LEN      64u
#define FLIGHTREC_MAX_TOPIC_LEN     96u
#define FLIGHTREC_MAX_ENCODING_LEN  32u
#define FLIGHTREC_MAX_SCHEMA_LEN    4096u
#define FLIGHTREC_MAX_PAYLOAD_LEN   16384u
#define FLIGHTREC_MAX_PATH_LEN      256u
#define FLIGHTREC_MAX_REASON_LEN    128u

typedef enum {
    FLIGHTREC_CRIT_SENSOR       = 1,
    FLIGHTREC_CRIT_SAFETY_CTRL  = 2,
    FLIGHTREC_CRIT_UNTRUSTED_AI = 3,
    FLIGHTREC_CRIT_DIAGNOSTICS  = 4
} flightrec_criticality_t;

typedef enum {
    FLIGHTREC_FAULT_NONE              = 0,
    FLIGHTREC_FAULT_KERNEL_DISCONNECT = 1, /* QNX _PULSE_CODE_DISCONNECT without clean unregister */
    FLIGHTREC_FAULT_HEARTBEAT_TIMEOUT = 2, /* Watchdog timer pulse deadline exceeded */
    FLIGHTREC_FAULT_ENVELOPE_BREACH   = 3, /* Safety controller rejected unsafe AI command */
    FLIGHTREC_FAULT_MANUAL_TRIGGER    = 4, /* Operator or CLI snapshot trigger */
    FLIGHTREC_FAULT_SANITIZER         = 5  /* Client's AddressSanitizer reported a memory error just before it aborts */
} flightrec_fault_kind_t;

typedef struct {
    char     client_name[FLIGHTREC_MAX_NAME_LEN];
    uint32_t criticality;
    uint32_t heartbeat_timeout_ms; /* 0 = disabled */
    int32_t  client_pid;           /* filled by server on QNX/Linux; hint from client */
    uint32_t client_id_out;        /* returned by server */
} flightrec_reg_client_t;

typedef struct {
    char     name[FLIGHTREC_MAX_NAME_LEN];
    char     encoding[FLIGHTREC_MAX_ENCODING_LEN];
    uint32_t data_len;
    uint16_t schema_id_out;
    uint16_t reserved;
    char     data[FLIGHTREC_MAX_SCHEMA_LEN];
} flightrec_reg_schema_t;

typedef struct {
    char     topic[FLIGHTREC_MAX_TOPIC_LEN];
    char     encoding[FLIGHTREC_MAX_ENCODING_LEN];
    uint16_t schema_id;
    uint16_t channel_id_out;
} flightrec_reg_channel_t;

typedef struct {
    uint32_t fault_kind;
    uint32_t severity; /* 1=INFO, 2=WARN, 3=ERROR, 4=FATAL */
    int32_t  offending_pid;
    uint32_t seal_snapshot; /* non-zero: immediately seal a crash-safe .mcap snapshot */
    char     source[FLIGHTREC_MAX_NAME_LEN];
    char     reason[FLIGHTREC_MAX_REASON_LEN];
} flightrec_fault_req_t;

typedef struct {
    char reason[FLIGHTREC_MAX_REASON_LEN];
    char snapshot_path_out[FLIGHTREC_MAX_PATH_LEN];
} flightrec_seal_req_t;

typedef struct {
    uint64_t messages_ingested;
    uint64_t messages_written;
    uint64_t bytes_written;
    uint64_t ring_drops;
    uint64_t active_clients;
    uint64_t crashed_clients;
    uint64_t fault_events;
    uint64_t snapshots_sealed;
    uint64_t qnx_cycles_per_sec;
    uint64_t ipc_ingest_p50_ns;
    uint64_t ipc_ingest_p99_ns;
    uint64_t ipc_ingest_max_ns;
    char     active_mcap_path[FLIGHTREC_MAX_PATH_LEN];
    char     last_snapshot_path[FLIGHTREC_MAX_PATH_LEN];
} flightrec_stats_t;

/* Fixed-size telemetry header written via write() / MsgSendv() */
typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t channel_id;
    uint32_t sequence;
    uint32_t payload_len;
    uint64_t publish_time_ns; /* 0 -> server assigns QNX monotonic/realtime ns */
} flightrec_msg_hdr_t;

/* QNX native devctl() command codes (shared numeric space on Linux POSIX transport) */
#if defined(__QNX__) || defined(__QNXNTO__)
#define FLIGHTREC_DCMD_BASE 0x46 /* 'F' */
#define DCMD_FLIGHTREC_REGISTER_CLIENT   ((uint32_t)__DIOTF(FLIGHTREC_DCMD_BASE, 1, flightrec_reg_client_t))
#define DCMD_FLIGHTREC_UNREGISTER_CLIENT ((uint32_t)__DION(FLIGHTREC_DCMD_BASE,  2))
#define DCMD_FLIGHTREC_REGISTER_SCHEMA   ((uint32_t)__DIOTF(FLIGHTREC_DCMD_BASE, 3, flightrec_reg_schema_t))
#define DCMD_FLIGHTREC_REGISTER_CHANNEL  ((uint32_t)__DIOTF(FLIGHTREC_DCMD_BASE, 4, flightrec_reg_channel_t))
#define DCMD_FLIGHTREC_INJECT_FAULT      ((uint32_t)__DIOT(FLIGHTREC_DCMD_BASE,  5, flightrec_fault_req_t))
#define DCMD_FLIGHTREC_SEAL_SNAPSHOT     ((uint32_t)__DIOTF(FLIGHTREC_DCMD_BASE, 6, flightrec_seal_req_t))
#define DCMD_FLIGHTREC_GET_STATS         ((uint32_t)__DIOF(FLIGHTREC_DCMD_BASE,  7, flightrec_stats_t))
#define DCMD_FLIGHTREC_HEARTBEAT         ((uint32_t)__DION(FLIGHTREC_DCMD_BASE,  8))
#else
#define DCMD_FLIGHTREC_REGISTER_CLIENT   0x4601u
#define DCMD_FLIGHTREC_UNREGISTER_CLIENT 0x4602u
#define DCMD_FLIGHTREC_REGISTER_SCHEMA   0x4603u
#define DCMD_FLIGHTREC_REGISTER_CHANNEL  0x4604u
#define DCMD_FLIGHTREC_INJECT_FAULT      0x4605u
#define DCMD_FLIGHTREC_SEAL_SNAPSHOT     0x4606u
#define DCMD_FLIGHTREC_GET_STATS         0x4607u
#define DCMD_FLIGHTREC_HEARTBEAT         0x4608u
#endif

/* POSIX UNIX-socket framing envelope (used only on non-QNX Linux host build) */
#define FLIGHTREC_POSIX_OP_DEVCTL 1u
#define FLIGHTREC_POSIX_OP_WRITE  2u
#define FLIGHTREC_POSIX_OP_READ   3u

typedef struct {
    uint32_t magic;
    uint32_t op;
    uint32_t cmd;
    uint32_t payload_len;
} flightrec_posix_frame_t;

typedef struct {
    int32_t  status; /* 0 = EOK, else errno */
    uint32_t payload_len;
} flightrec_posix_reply_t;

#ifdef __cplusplus
}
#endif

#endif /* FLIGHTREC_PROTOCOL_H */
