; TrinityXSX catalog inside the existing PS5 Wine runtime.
; Note: prospero-win [debug] env only accepts prefixes: PW_, DXVK_, VKD3D_, MESA_, GALLIUM_, ZINK_, RADV_, VK_
; UCL_* variables are rejected (PW_ERR_UNSUPPORTED); configure UCL via ucl.toml or UCL's built-in Wine defaults.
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
