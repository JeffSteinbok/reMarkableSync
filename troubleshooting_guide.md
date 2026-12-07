# Troubleshoot connections

## USB

1. Check that the tablet is awake and that you're using a USB cable that supports data. If possible, connect it directly to your computer.
2. Confirm that SSH access is available on your device. See [Device Compatibility](README.md#device-compatibility) for setup requirements.
3. Run `ping 10.11.99.1` to check whether your computer can reach the tablet. If it cannot, check that the USB network adapter is present and try a different cable or port.
4. Test SSH directly. Use the SSH password shown in the tablet's settings.

   ```bash
   ssh -v -o ConnectTimeout=10 root@10.11.99.1
   ```

A timeout points to a connection problem. If SSH reaches the password prompt but rejects the password, verify it on the tablet and run `reMarkableSync config` to update the saved credential.

## Wi-Fi

Follow the [Wi-Fi setup steps](README.md#wi-fi-connection) to enable SSH over Wi-Fi. Connect the tablet and computer to the same network. If discovery fails, enter the tablet's current IP address in the wizard or pass it with `--wifi-host`.

## Cloud

Cloud mode uses a device pairing code instead of SSH. See [Cloud Connection](README.md#cloud-connection) to set up or repeat pairing.

If the problem persists, [capture a debug log](docs/debug-logs.md) and redact private details before sharing it.
