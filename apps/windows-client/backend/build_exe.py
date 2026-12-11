#!/usr/bin/env python3
"""
PyInstaller build script to package backend as standalone .exe
Run with: python3 backend/build_exe.py
Output: backend/dist/valentina_backend.exe (Windows) or valentina_backend (Linux/Mac)
"""

import os
import sys
import subprocess
import platform
from pathlib import Path

# Detect OS
IS_WINDOWS = platform.system() == 'Windows'

# Paths
PROJECT_ROOT = Path(__file__).parent.parent
BACKEND_DIR = PROJECT_ROOT / 'backend'
DIST_DIR = BACKEND_DIR / 'dist'

# Ensure dist folder exists
DIST_DIR.mkdir(exist_ok=True)

# Build command for PyInstaller
def build_backend_exe():
    serve_py = BACKEND_DIR / 'serve_local.py'

    # PyInstaller arguments
    args = [
        'pyinstaller',
        '--onefile',  # Single executable
        '--windowed' if IS_WINDOWS else '',  # No console window on Windows
        '--name', 'valentina_backend',
        '--distpath', str(DIST_DIR),
        '--workpath', str(BACKEND_DIR / 'build'),
        '--specpath', str(BACKEND_DIR),
        '--hidden-import=sqlite3',
        '--hidden-import=json',
        '--hidden-import=datetime',
        '--hidden-import=db',
        '--hidden-import=ollama_service',
        str(serve_py)
    ]

    # Remove empty strings
    args = [arg for arg in args if arg]

    print(f"Building backend executable for {platform.system()}...")
    print(f"Command: {' '.join(args)}")

    result = subprocess.run(args, cwd=str(BACKEND_DIR))

    if result.returncode == 0:
        exe_name = 'valentina_backend.exe' if IS_WINDOWS else 'valentina_backend'
        exe_path = DIST_DIR / exe_name
        print(f"\n✓ Build successful!")
        print(f"Executable: {exe_path}")
        print(f"Size: {exe_path.stat().st_size / (1024*1024):.1f} MB")
    else:
        print(f"\n✗ Build failed with code {result.returncode}")
        sys.exit(1)

if __name__ == '__main__':
    # Check pyinstaller is installed
    try:
        subprocess.run(['pyinstaller', '--version'],
                      capture_output=True,
                      check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("PyInstaller not found. Installing...")
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'pyinstaller'],
                      check=True)

    build_backend_exe()
