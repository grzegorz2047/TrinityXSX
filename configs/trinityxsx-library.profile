; TrinityXSX catalog inside the existing PS5 Wine runtime.
[application]
id = trinityxsx-library
name = TrinityXSX
executable = C:\UCL\ucl-library.exe
working_directory = C:\UCL
arguments = library C:\UCL\games
dll_overrides = d3d12,d3d12core,dxgi,d3d11=n
prefix = default
runtime = wine-wow64
architecture = pe64
graphics = dxvk

[display]
desktop = 1920x1080

[input]
mode = xinput

[debug]
winedebug = -all
env = VKD3D_SHADER_CACHE_PATH=C:/UCL/cache/trinityxsx-library
env = VKD3D_DEBUG=none
env = VKD3D_LOG_FILE=C:/UCL/vkd3d-trinityxsx-library.log
env = DXVK_LOG_PATH=C:/UCL
env = UCL_PSO_PRELOAD_CAP=256
env = UCL_PSO_AHEAD=0
env = UCL_PSO_TIGHT_VRAM_EVICT=1
env = UCL_LIVE_MIP_EVICT=1
env = UCL_VRAM_POOL_COMPACT=1
env = UCL_SPARSE_COMPACT=1
env = UCL_COMPACT_HISTORY_PACK=1
