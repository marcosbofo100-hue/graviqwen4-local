# Compilar Basalt desde `main` en Windows 11 (NVIDIA Blackwell / RTX 50)

Guía reproducible para compilar [`jesdga95/basalt`](https://github.com/jesdga95/basalt) desde código fuente en Windows x64 cuando `main` incorpora nuevos modelos, kernels o cuantizaciones (por ejemplo **STQ denso para Muse Glimmer 1.5**, PR `#3637`) antes de que se publique el próximo release precompilado.

---

## 1. Requisitos previos (instalación única)

> **Orden importante:** instala **Visual Studio 2022 Build Tools (C++)** **antes** que **NVIDIA CUDA Toolkit**, para que el instalador de CUDA registre correctamente la integración con MSVC.

```powershell
# 1. CMake y Ninja
winget install --id Kitware.CMake --exact --accept-package-agreements --accept-source-agreements
winget install --id Ninja-build.Ninja --exact --accept-package-agreements --accept-source-agreements

# 2. Visual Studio 2022 Build Tools (workload Desktop C++ + Windows SDK)
winget install --id Microsoft.VisualStudio.2022.BuildTools --exact --accept-package-agreements --accept-source-agreements --override "--wait --passive --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"

# 3. NVIDIA CUDA 13.x Toolkit (despues de VS Build Tools)
winget install --id Nvidia.CUDA --exact --accept-package-agreements --accept-source-agreements
```

Herramientas verificadas en este equipo (`2026-12-21`):
- `CMake 4.4.4` · `Ninja 1.13.2` · `MSVC 19.44` (`VS 2022 BuildTools 17.14`) · `CUDA 13.5.79` · `Driver NVIDIA 621.47` (`sm_120`).

---

## 2. Cómo recompilar en 1 comando (cada vez que quieras actualizar `main`)

Ejecuta desde la raíz del repositorio [`scripts/build_basalt_source.ps1`](../scripts/build_basalt_source.ps1):

```powershell
# Compilacion rapida (solo Qwen4 + Muse Glimmer, ~5-6 min en Ryzen 5 9600X):
powershell -ExecutionPolicy Bypass -File scripts\build_basalt_source.ps1

# Compilacion completa (todas las arquitecturas de Basalt):
powershell -ExecutionPolicy Bypass -File scripts\build_basalt_source.ps1 -Models "all"

# Recompilacion limpia desde cero tras cambios grandes en CMake:
powershell -ExecutionPolicy Bypass -File scripts\build_basalt_source.ps1 -Clean
```

### Qué hace automáticamente `build_basalt_source.ps1`
1. Refresca el `PATH` desde el registro de Windows y localiza `cl.exe` (`vcvarsall.bat x64`), `cmake`, `ninja` y el último `nvcc.exe` (`CUDA 13.x`).
2. Clona o actualiza `https://github.com/jesdga95/basalt.git` (`main`) en `C:\basalt\src`.
3. Configura CMake con **Ninja + Release + `sm_120`** y compila en paralelo (`540` targets para `qwen4exp;museglimmer` en `~354 s`).
4. Empaqueta una carpeta independiente en `C:\basalt\basalt-v<X.Y.Z+1>-dev-<sha>-windows-x64` con:
   - `bin\basalt.exe`, `bin\basalt-bench.exe`, `bin\cublas64_13.dll`, `bin\cublasLt64_13.dll`
   - `serve\`, `data\` (`data\flags.toml` es obligatorio), `tools\` (`tools\model_file.py` requerido por `serve`), `pyproject.toml`, `uv.lock`
   - `.venv` sincronizado con `uv sync`.
5. Ejecuta `basalt.exe --version` y `basalt.exe doctor` (falla si detecta algún problema).

---

## 3. Convención de versiones y convivencia con releases oficiales

El script numera el paquete compilado sumando `+1` al *patch* de `CMakeLists.txt` con el sufijo `-dev-<sha>` (por ejemplo, si `CMakeLists.txt` dice `0.10.0`, genera `C:\basalt\basalt-v0.10.1-dev-6abc13f-windows-x64`):

- `start_basalt.ps1` ordena por SemVer y nombre descendente:
  - `basalt-v0.10.1-dev-6abc13f-windows-x64` **gana automáticamente** a `basalt-v0.10.0-windows-x64`.
  - Cuando salga el release oficial **`v0.10.1`** (`basalt-v0.10.1-windows-x64`, `'w' > 'd'`) o **`v0.11.0`**, el release oficial **toma prioridad automáticamente** sin tocar nada.
- Para volver a una versión anterior, basta con mover/borrar la carpeta `-dev-` en `C:\basalt\` o pasar `-BasaltDir`.

---

## 4. Benchmark rápido tras compilar

```powershell
# Muse Glimmer 1.5 30B STQ 3.00bpw (16 GB VRAM todo incluido + DFlash-2)
& "C:\basalt\basalt-v0.10.1-dev-6abc13f-windows-x64\bin\basalt-bench.exe" `
  --model "C:\models\basalt\Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt" `
  --kv int8 --spec 16 --vram-reserve-mib 400 --seed 42

# Qwen4 35B-A3B NVFP4
& "C:\basalt\basalt-v0.10.1-dev-6abc13f-windows-x64\bin\basalt-bench.exe" `
  --model "C:\models\basalt\Qwen4-35B-A3B-NVFP4.basalt" `
  -p 16384 -t conv,struct,prose --seed 42 -- `
  --kv int8 --ple-io ram --max-context 131072 --pool-workers 10 --vram-reserve-mib 700
```

## 5. Parche local opcional: anillos SWA en `int8` bajo `--kv nvfp4` (Muse Glimmer)

En upstream `jesdga95/basalt`, `layer_kv()` mantiene los 39 anillos de ventana deslizante (SWA) en `fp16` cuando se usa `--kv nvfp4` (`+~73 MiB` fijos de VRAM). En [`C:\basalt\src\include\basalt\models\museglimmer\kernels.hpp`](file:///C:/basalt/src/include/basalt/models/museglimmer/kernels.hpp#L58) se aplica un parche de 1 línea:

```cpp
// Antes:
constexpr KvType layer_kv(KvType t, bool window) { return t == KvType::N4 && window ? KvType::F16 : t; }
// Después (parche local graviqwen4):
constexpr KvType layer_kv(KvType t, bool window) { return t == KvType::N4 && window ? KvType::I8 : t; }
```

- **Impacto medido (`RTX 5070 Ti 16 GB`, `FreeVRAM = 14,757 MiB`):** permite cargar **Muse Glimmer 1.5 STQ 3.00bpw** con **`--max-context 131072` (128K) + `D:ON` (`--spec 16`) + `V:ON` (`--vision dynamic`) + `--kv nvfp4`** en `6.7 s` (`2.2 s` pesos), dejando **`1,081 MiB` de VRAM libres** tras cargar (`KV pool: 1.04 GiB / 296,981 pos @ 3.7 KiB`).
- **Compilación incremental:** tras editar la línea, ejecuta:
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts\build_basalt_source.ps1 -SkipPull
  ```
  (`30/30` targets en `~12.4 s`).
- **Aviso importante:** ejecutar `scripts\build_basalt_source.ps1` **sin** `-SkipPull` hace `git reset --hard origin/main` en `C:\basalt\src` y sobrescribe este parche. Tras cualquier pull de `main`, vuelve a comprobar la línea 58 de `kernels.hpp` antes de recompilar (o si upstream ya incorporó el cambio, actualiza `$kvRingExtra` / comentario en `scripts/start_basalt.ps1`).

---

## 6. Notas y trampas conocidas en Windows
- **`data\flags.toml` obligatorio:** sin copiar la carpeta `data/` desde `C:\basalt\src\data`, `basalt doctor` y `basalt serve` fallan al importar `serve/flag_table.py`. El script ya lo copia automáticamente.
- **No uses caracteres no-ASCII (como `—`) en scripts `.ps1` sin BOM:** Windows PowerShell 5.1 interpreta UTF-8 sin BOM como Windows-1252 y puede romper comillas de cadena.
- **Lista de modelos compilables (`-Models`):** consulta `C:\basalt\src\cmake\models.cmake` (`qwen4exp`, `museglimmer`, `deepseek41`, `gemma4`, `qwen35`, `qwen35moe`, `hy4flash`, `inkling2`, `ernie55`, `glm5next`, `mistral5`, o `all`).
