# NOTE: secrets in this mirror are redacted by firm-config-snapshot
#!/bin/bash
read -r PASSWORD
EXPECTED_SECRET=<redacted>

if [[ "$PAM_USER" == "admin" || "$PAM_USER" == "rohan" ]]; then
    if [[ "$PASSWORD" == "$EXPECTED_SECRET" ]]; then
        exit 0
    fi
fi
exit 1
