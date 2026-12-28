rule EICAR_Test_File
{
    meta:
        description = "Standard harmless antivirus test file (EICAR)"
        reference = "https://www.eicar.org/"
        severity = "test"
    strings:
        $eicar = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    condition:
        $eicar
}

rule PowerShell_Encoded_Payload
{
    meta:
        description = "PowerShell launched with a long encoded command"
        severity = "high"
    strings:
        $enc = /powershell(\.exe)?[^\n]{0,120}-(enc|encodedcommand)\s+[A-Za-z0-9+\/=]{80,}/ nocase
    condition:
        $enc
}

rule Suspicious_Download_Cradle
{
    meta:
        description = "In-memory download-and-execute pattern"
        severity = "high"
    strings:
        $ps = /(IEX|Invoke-Expression)[^\n]{0,160}(DownloadString|Net\.WebClient)/ nocase
        $py = /exec\s*\(\s*(requests\.get|urlopen)/
    condition:
        any of them
}