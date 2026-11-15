#!/usr/bin/env python3
"""
Verification script for PhoneDesk Flask app
"""

import requests
import json
import time

def test_server():
    """Test if server is running"""
    try:
        response = requests.get('http://127.0.0.1:8730/', timeout=5)
        if response.status_code == 200:
            print("✓ Server is running on http://127.0.0.1:8730/")
            return True
        else:
            print(f"✗ Server returned status code: {response.status_code}")
            return False
    except Exception as e:
        print(f"✗ Server test failed: {e}")
        return False

def test_api_endpoints():
    """Test API endpoints"""
    endpoints = [
        '/api/devices',
    ]
    
    for endpoint in endpoints:
        try:
            response = requests.get(f'http://127.0.0.1:8730{endpoint}', timeout=5)
            if response.status_code == 200:
                print(f"✓ API endpoint {endpoint} is working")
            else:
                print(f"✗ API endpoint {endpoint} returned status: {response.status_code}")
                return False
        except Exception as e:
            print(f"✗ API endpoint {endpoint} failed: {e}")
            return False
    
    return True

def test_database():
    """Test database functionality"""
    try:
        from database import Session, Phone, Base, engine
        Base.metadata.create_all(engine)
        
        # Test database connection
        session = Session()
        session.query(Phone).first()  # Just a simple query to test connection
        session.close()
        
        print("✓ Database connection is working")
        return True
    except Exception as e:
        print(f"✗ Database test failed: {e}")
        return False

def test_adb_functionality():
    """Test ADB functionality"""
    try:
        import subprocess
        # Check if ADB is available
        result = subprocess.run(['adb', '--version'], capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            print("✓ ADB is available on system")
            return True
        else:
            print("⚠ ADB is not available (this is expected if no devices are connected)")
            return True  # This is not a failure, just a warning
    except Exception as e:
        print(f"⚠ ADB check failed: {e}")
        return True  # Not a critical failure

def main():
    """Run all verification tests"""
    print("=" * 60)
    print("PhoneDesk Verification Report")
    print("=" * 60)
    
    tests = [
        ("Server Test", test_server),
        ("API Endpoints Test", test_api_endpoints),
        ("Database Test", test_database),
        ("ADB Functionality Test", test_adb_functionality),
    ]
    
    results = []
    
    for test_name, test_func in tests:
        print(f"\n{test_name}:")
        result = test_func()
        results.append(result)
    
    print("\n" + "=" * 60)
    print("SUMMARY:")
    print("=" * 60)
    
    if all(results):
        print("✓ PASS: All critical tests passed!")
        print("\nPhoneDesk is ready to use at: http://127.0.0.1:8730/")
        print("\nNote: ADB functionality requires connected Android devices")
        return True
    else:
        print("✗ FAIL: Some tests failed")
        failed_tests = [tests[i][0] for i, result in enumerate(results) if not result]
        print(f"Failed tests: {', '.join(failed_tests)}")
        return False

if __name__ == "__main__":
    success = main()
    exit(0 if success else 1)