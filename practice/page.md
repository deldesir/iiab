### What it takes
### How to follow it
### 1. Start from the stick
```sh
sudo -i
```
```sh
ls /sys/firmware/efi
```
```sh
systemctl mask --runtime sleep.target suspend.target
```
```sh
lsblk -e7 -o NAME,SIZE,FSTYPE,MOUNTPOINTS
```
### 2. The full copy, compared
```sh
mkdir /copy
umount /dev/sda1
mount /dev/sda1 /copy
```
```sh
df -h /copy
```
```sh
dd if=/dev/nvme0n1 of=/copy/all.img bs=4M conv=fsync status=progress
```
```sh
umount /copy
mount /dev/sda1 /copy
cmp /dev/nvme0n1 /copy/all.img && echo SAME
```
```sh
umount /copy
```
### 3. A little smaller
```sh
e2fsck -f -p /dev/nvme0n1p2
```
```sh
resize2fs /dev/nvme0n1p2 230G
```
```sh
parted /dev/nvme0n1 resizepart 2 242000MiB
```
```sh
parted /dev/nvme0n1 mkpart boot ext4 242000MiB 100%
lsblk /dev/nvme0n1
```
```sh
e2fsck -f -p /dev/nvme0n1p2
mkfs.ext4 -L boot /dev/nvme0n1p3
```
### 4. Encrypted in place
```sh
cryptsetup reencrypt --encrypt --reduce-device-size 32M /dev/nvme0n1p2
```
```sh
cryptsetup reencrypt --resume-only /dev/nvme0n1p2
```
### 5. The start asks for the passphrase
```sh
cryptsetup open /dev/nvme0n1p2 cryptroot
e2fsck -f -p /dev/mapper/cryptroot
resize2fs /dev/mapper/cryptroot
```
```sh
mount /dev/mapper/cryptroot /mnt
mkdir /new
mount /dev/nvme0n1p3 /new
cp -a /mnt/boot/. /new
umount /new
mount /dev/nvme0n1p3 /mnt/boot
mount /dev/nvme0n1p1 /mnt/boot/efi
```
```sh
cp -n /mnt/etc/fstab /mnt/etc/fstab.old
echo /dev/nvme0n1p3 /boot ext4 defaults 0 2 >> /mnt/etc/fstab
echo cryptroot /dev/nvme0n1p2 none luks,discard > /mnt/etc/crypttab
cat /mnt/etc/fstab /mnt/etc/crypttab
```
```sh
mount --rbind /dev /mnt/dev
mount --rbind /proc /mnt/proc
mount --rbind /sys /mnt/sys
mount --rbind /run /mnt/run
chroot /mnt update-initramfs -u -k all
```
```sh
chroot /mnt grub-install
chroot /mnt update-grub
chroot /mnt lsinitrd /boot/initrd.img | grep etc/crypttab
```
```sh
reboot
```
### If it's cut short
```sh
cryptsetup reencrypt --resume-only /dev/nvme0n1p2
```
```sh
cryptsetup repair /dev/nvme0n1p2
```
### 6. The recovery key
```sh
lsblk
```
```sh
sudo systemd-cryptenroll --recovery-key /dev/nvme0n1p2
```
### 7. The days after
```sh
sudo shred -n 1 -u all.img
```
### The way back
```sh
mkdir /copy
umount /dev/sda1
mount -o ro /dev/sda1 /copy
ls -l /copy/all.img
```
```sh
dd if=/copy/all.img of=/dev/nvme0n1 bs=4M conv=fsync status=progress
cmp /dev/nvme0n1 /copy/all.img && echo SAME
reboot
```
