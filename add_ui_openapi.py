import sys

def run():
    print("WARNING: add_ui_openapi.py is DEPRECATED.")
    print("This script was used to inject legacy UI endpoints into the OpenAPI spec.")
    print("The OpenAPI spec (openapi_kernel_only.yaml) has been manually updated with UI Computer Use V2.")
    print("Running this script would overwrite and destroy the new V2 definitions.")
    print("No changes were made.")
    sys.exit(0)

if __name__ == '__main__':
    run()
