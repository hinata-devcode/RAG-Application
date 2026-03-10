import os
if os.environ.get('GEMINI_API_KEY'):
    print("Key found!")
else:
    print("Key is missing!")
