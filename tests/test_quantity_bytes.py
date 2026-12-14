"""#20-8: Kubernetes quantities in every form the API server stores them.

Kubernetes keeps some sizes in a canonical form of its own: 1.1Gi is stored as
1181116006400m and 1.5M as 1500k. The class move, Restore into app and VM
usage read those as zero (their own tests: test_reclass, test_restore_swap); they now share one parser, which reads them all."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_memory as MEMORY
import homestead_vmusage as VMUSAGE

GiB = 1024 ** 3


class QuantityBytesTests(unittest.TestCase):
    def test_every_suffix_kubernetes_writes(self):
        for text, want in (("20Gi", 20 * GiB), ("1500k", 1_500_000), ("1181116006400m", 1181116007),
                           ("2Ti", 2 * 1024 ** 4), ("1Pi", 1024 ** 5), ("3E", 3 * 10 ** 18), ("1e3", 1000),
                           ("512", 512), ("1.5Gi", 3 * GiB // 2), ("2K", 2000)):
            with self.subTest(text=text):
                self.assertEqual(want, MEMORY.quantity_bytes(text))

    def test_the_largest_byte_count_still_reads(self):
        self.assertEqual(2**63 - 1, MEMORY.quantity_bytes(str(2**63 - 1)))
        self.assertEqual(7 * 1024 ** 6, MEMORY.quantity_bytes("7Ei"))
        self.assertEqual(0, MEMORY.quantity_bytes("8Ei"), "past 2**63 - 1 bytes, as bytes_for")

    def test_what_is_not_a_quantity_is_zero(self):
        for text in (None, "", "lots", "10 Gi", "-1Gi", "1Zi", "9Ei", "1e999999", "1e9999999", "1e99999999999"):
            with self.subTest(text=text):
                self.assertEqual(0, MEMORY.quantity_bytes(text))


class CallerTests(unittest.TestCase):
    def test_vm_memory_use_reads_k(self):
        usage = VMUSAGE._cpu_and_memory([{"metadata": {"namespace": "lab", "labels": {"vm.kubevirt.io/name": "vm1"}},
                                         "containers": [{"usage": {"cpu": "0", "memory": "1500k"}}]}])
        self.assertEqual(1_500_000, usage[("lab", "vm1")]["mem"])


if __name__ == "__main__":
    unittest.main()
