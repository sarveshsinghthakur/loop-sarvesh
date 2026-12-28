import sys
import os
sys.path.insert(0, os.getcwd())

# Test 1: Import the app
print("Test 1: Importing app...")
try:
    from cli.main import app
    print("  PASS: app imported successfully")
except Exception as e:
    print(f"  FAIL: {e}")
    sys.exit(1)

# Test 2: Check the interactive function
print("\nTest 2: Checking interactive function...")
try:
    from cli.main import interactive
    print("  PASS: interactive function available")
except Exception as e:
    print(f"  FAIL: {e}")

# Test 3: Check serve function
print("\nTest 3: Checking serve function...")
try:
    from cli.main import serve
    print("  PASS: serve function available")
except Exception as e:
    print(f"  FAIL: {e}")

# Test 4: Check tui command
print("\nTest 4: Checking tui command...")
try:
    # Just check the function exists
    import inspect
    source = inspect.getsource(app)
    if "tui" in source:
        print("  PASS: tui command found in app")
    else:
        print("  INFO: tui not in app source (may be separate)")
except Exception as e:
    print(f"  FAIL: {e}")

print("\nAll basic tests completed.")
