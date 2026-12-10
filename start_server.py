#!/usr/bin/env python3
"""
Startup script for AI Assistant Server
Checks dependencies and starts the appropriate server
"""

import os
import sys
import subprocess
import importlib.util

def check_dependencies():
    """Check if required packages are installed"""
    required = {
        'websockets': 'websockets',
        'numpy': 'numpy',
        'yaml': 'PyYAML',
        'openai': 'openai',
    }

    missing = []
    for module, package in required.items():
        if importlib.util.find_spec(module) is None:
            missing.append(package)

    if missing:
        print(f"Missing packages: {', '.join(missing)}")
        print("Install with: pip install " + " ".join(missing))
        return False
    return True

def check_openai_key():
    """Check if OpenAI API key is set"""
    if not os.getenv("OPENAI_API_KEY"):
        print("ERROR: OPENAI_API_KEY environment variable not set!")
        print("Set it with:")
        print("  Windows PowerShell: $env:OPENAI_API_KEY='your-key-here'")
        print("  Windows CMD: set OPENAI_API_KEY=your-key-here")
        print("  Linux/Mac: export OPENAI_API_KEY='your-key-here'")
        return False
    return True

def get_local_ip():
    """Get local IP address"""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return "127.0.0.1"

def main():
    print("=" * 50)
    print("AI Assistant Server Startup")
    print("=" * 50)

    # Check dependencies
    if not check_dependencies():
        sys.exit(1)

    # Check OpenAI key
    if not check_openai_key():
        sys.exit(1)

    # Show local IP for ESP32 config
    local_ip = get_local_ip()
    print(f"\nYour local IP: {local_ip}")
    print(f"Update ESP32 firmware with SERVER_HOST = \"{local_ip}\"")
    print(f"Server will run on port 8765")

    # Choose server
    print("\nSelect server mode:")
    print("1. Simple (OpenAI API for STT+LLM+TTS) - Recommended")
    print("2. Local (Whisper+Coqui TTS) - Requires GPU, more setup")
    choice = input("Enter choice (1 or 2): ").strip()

    server_file = "server_simple.py" if choice == "1" else "server.py"

    if not os.path.exists(server_file):
        print(f"Error: {server_file} not found!")
        sys.exit(1)

    print(f"\nStarting {server_file}...")
    print("Press Ctrl+C to stop\n")

    # Run server
    try:
        subprocess.run([sys.executable, server_file], check=True)
    except KeyboardInterrupt:
        print("\nServer stopped")
    except subprocess.CalledProcessError as e:
        print(f"Server error: {e}")

if __name__ == "__main__":
    main()