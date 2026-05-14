# Setup pack structure
$workspace = "C:\Users\NCO\OneDrive\Desktop\test workflow\branch\protocol v2\protocol"
Set-Location $workspace

# Create directories
New-Item -ItemType Directory -Force -Path packs\core\connectors, packs\core\playbooks, packs\core\verbs | Out-Null

# Copy files
Copy-Item connectors\dev.mock.yaml packs\core\connectors\dev.mock.yaml -Force
Copy-Item playbooks\printer_auto_fix.v1.yaml packs\core\playbooks\printer_auto_fix.yaml -Force
Copy-Item verbs\phone_backup.json packs\core\verbs\phone_backup.json -Force

Write-Host "Pack structure created successfully"

