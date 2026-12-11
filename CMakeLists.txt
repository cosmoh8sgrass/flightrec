cmake_minimum_required(VERSION 3.16)
project(qnx_mcap_flightrec VERSION 1.0.0 LANGUAGES C CXX)

# install() below uses CMAKE_INSTALL_BINDIR; without this it is only set when
# ports/mcap happens to include GNUInstallDirs first.
include(GNUInstallDirs)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Put every executable (including ports/mcap targets) at the top of the
# build dir, where deployment scripts expect them.
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")

# Include our foxglove/mcap QNX 8.0 port (provides mcap::mcap + mcap_qnx_tests)
add_subdirectory(ports/mcap)

find_package(Threads REQUIRED)

# Platform-specific transport for /dev/flightrec daemon
if(QNX)
    set(FLIGHTREC_TRANSPORT_SRC flightrec/daemon/resmgr_qnx.cpp)
    set(FLIGHTREC_PLATFORM_LIBS socket)
else()
    set(FLIGHTREC_TRANSPORT_SRC flightrec/daemon/transport_posix.cpp)
    set(FLIGHTREC_PLATFORM_LIBS "")
endif()

add_executable(flightrec_daemon
    flightrec/daemon/main.cpp
    flightrec/daemon/mcap_sink.cpp
    ${FLIGHTREC_TRANSPORT_SRC}
)
target_include_directories(flightrec_daemon PRIVATE
    flightrec/include
    flightrec/daemon
)
target_link_libraries(flightrec_daemon PRIVATE
    mcap::mcap
    Threads::Threads
    ${FLIGHTREC_PLATFORM_LIBS}
)

add_executable(flightrec_ctl flightrec/ctl/flightrec_ctl.cpp)
target_include_directories(flightrec_ctl PRIVATE flightrec/include)
target_link_libraries(flightrec_ctl PRIVATE ${FLIGHTREC_PLATFORM_LIBS})

add_executable(veh_ctrl flightrec/sim/veh_ctrl.cpp)
target_include_directories(veh_ctrl PRIVATE flightrec/include)
target_link_libraries(veh_ctrl PRIVATE Threads::Threads ${FLIGHTREC_PLATFORM_LIBS})

add_executable(perception_sim flightrec/sim/perception_sim.cpp)
target_include_directories(perception_sim PRIVATE flightrec/include)
target_link_libraries(perception_sim PRIVATE Threads::Threads ${FLIGHTREC_PLATFORM_LIBS})

add_executable(ai_planner flightrec/sim/ai_planner.cpp)
target_include_directories(ai_planner PRIVATE flightrec/include)
target_link_libraries(ai_planner PRIVATE Threads::Threads ${FLIGHTREC_PLATFORM_LIBS})

add_executable(cpu_load flightrec/sim/cpu_load.cpp)
target_include_directories(cpu_load PRIVATE flightrec/include)
target_link_libraries(cpu_load PRIVATE Threads::Threads)

add_executable(secpol_verify flightrec/qnx/secpol_verify.cpp)
target_include_directories(secpol_verify PRIVATE flightrec/include)
target_link_libraries(secpol_verify PRIVATE ${FLIGHTREC_PLATFORM_LIBS})

option(FLIGHTREC_BUILD_ASAN_PLANNER "Build ai_planner_asan instrumented with AddressSanitizer + UBSan" OFF)
if(FLIGHTREC_BUILD_ASAN_PLANNER)
    add_executable(ai_planner_asan flightrec/sim/ai_planner.cpp)
    target_include_directories(ai_planner_asan PRIVATE flightrec/include)
    target_compile_options(ai_planner_asan PRIVATE -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer)
    if(QNX)
        # QNX q++ does not implicitly link sanitizer runtimes for -fsanitize
        target_compile_definitions(ai_planner_asan PRIVATE _QNX_SOURCE)
        target_link_libraries(ai_planner_asan PRIVATE asan ubsan Threads::Threads ${FLIGHTREC_PLATFORM_LIBS})
    else()
        target_link_options(ai_planner_asan PRIVATE -fsanitize=address,undefined)
        target_link_libraries(ai_planner_asan PRIVATE Threads::Threads ${FLIGHTREC_PLATFORM_LIBS})
    endif()
endif()

if(QNX)
    foreach(tgt flightrec_daemon flightrec_ctl veh_ctrl perception_sim ai_planner cpu_load secpol_verify)
        target_compile_definitions(${tgt} PRIVATE _QNX_SOURCE)
    endforeach()
endif()

install(TARGETS
    flightrec_daemon
    flightrec_ctl
    veh_ctrl
    perception_sim
    ai_planner
    cpu_load
    secpol_verify
    RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
)
