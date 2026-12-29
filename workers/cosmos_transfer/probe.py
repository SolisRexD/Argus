"""One bounded, UUID-scoped CUDA probe. The caller rescans after this process exits."""
import os
import sys
import time

from gpu_guard import select_gpus


if __name__ == "__main__":
    uid, = select_gpus(sys.argv[1:], 1)
    os.environ["CUDA_VISIBLE_DEVICES"] = uid
    import torch

    if torch.cuda.device_count() != 1 or "GPU-" + str(torch.cuda.get_device_properties(0).uuid) != uid:
        raise SystemExit(2)
    buffer = torch.zeros(8 * 1024 * 1024, dtype=torch.uint8, device="cuda:0")
    torch.cuda.synchronize()
    time.sleep(2)
