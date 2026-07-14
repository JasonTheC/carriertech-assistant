#!/bin/bash
set -e

echo ">>> Copying updated usb_intf.c with 0bda:b832 support..."
cp /home/server/Desktop/Agent/88x2bu-20210702/os_dep/linux/usb_intf.c \
   /usr/src/rtl88x2bu-5.13.1/os_dep/linux/usb_intf.c

grep "0xB832" /usr/src/rtl88x2bu-5.13.1/os_dep/linux/usb_intf.c \
  && echo ">>> ID confirmed in source." || { echo "ERROR: ID not found!"; exit 1; }

echo ">>> Rebuilding DKMS module..."
dkms build rtl88x2bu/5.13.1

echo ">>> Installing DKMS module..."
dkms install rtl88x2bu/5.13.1 --force

echo ">>> Unloading conflicting modules..."
rmmod 88x2bu rtw88_8822bu rtw88_usb rtw88_8822b rtw88_core mac80211 2>/dev/null || true

echo ">>> Loading fixed driver..."
modprobe 88x2bu
sleep 3

echo ">>> Checking for WiFi interface..."
ip link show | grep -E "wlan|wlp" && echo "SUCCESS: WiFi interface found!" \
  || echo "No wlan interface yet - check journalctl -k for errors."

echo ">>> Making it persistent on boot (blacklist conflicting in-kernel driver)..."
echo "blacklist rtw88_8822bu" > /etc/modprobe.d/rtw88-blacklist.conf
echo "blacklist rtw88_8822b"  >> /etc/modprobe.d/rtw88-blacklist.conf
echo "blacklist rtw88_usb"    >> /etc/modprobe.d/rtw88-blacklist.conf
depmod -a

echo ">>> Done. The 88x2bu DKMS driver now supports your 0bda:b832 dongle."
echo "    The conflicting in-kernel rtw88_8822bu has been blacklisted."
