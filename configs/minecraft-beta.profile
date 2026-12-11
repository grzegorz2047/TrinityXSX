; Minecraft Preview (1.18.3064.0 Scarlett) - UCL under prospero-win (TrinityXSX)
; Uwaga: prospero-win w [debug] env akceptuje wylacznie prefiksy:
;   PW_, DXVK_, VKD3D_, MESA_, GALLIUM_, ZINK_, RADV_, VK_
; Zmienne UCL_* sa odrzucane (status=unsupported), wiec konfiguracja UCL idzie przez ucl.toml.
[application]
id = minecraft-beta
name = Minecraft Preview (UCL)
executable = C:\UCL\ucl.exe
working_directory = C:\UCL
arguments = run --in-process C:\UCL\games\minecraft-beta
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
winedebug = err+all
env = VKD3D_SHADER_CACHE_PATH=C:/UCL/cache/minecraft-beta
env = VKD3D_DEBUG=warn
env = VKD3D_LOG_FILE=C:/UCL/vkd3d-minecraft.log
env = DXVK_LOG_PATH=C:/UCL
