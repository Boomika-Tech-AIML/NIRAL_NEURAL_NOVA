"""
Reference pricing for ESTIMATED hourly EC2 cost.

IMPORTANT / HONESTY NOTE:
- These numbers are STATIC REFERENCE VALUES for the most common on-demand
  Linux instance types (US East region, shared tenancy) used ONLY to
  *estimate* idle-resource cost when AWS Cost Explorer cannot provide
  resource-level data.
- They are NOT live AWS prices and NOT billing data. The UI labels every
  number computed from them as "estimated"; actual costs always come from
  AWS Cost Explorer (data_source = AWS_COST_EXPLORER).
- For precise regional pricing, enable Cost Explorer resource-level data
  or integrate the AWS Price List API (out of scope for v1).
"""

# Approximate on-demand Linux hourly price in USD (us-east-1 reference).
INSTANCE_HOURLY_PRICES: dict[str, float] = {
    # t-family (burstable)
    "t1.micro": 0.021,
    "t2.nano": 0.0059, "t2.micro": 0.0116, "t2.small": 0.023,
    "t2.medium": 0.0464, "t2.large": 0.0928, "t2.xlarge": 0.1856,
    "t3.nano": 0.0052, "t3.micro": 0.0104, "t3.small": 0.0208,
    "t3.medium": 0.0416, "t3.large": 0.0832, "t3.xlarge": 0.1664,
    "t3a.nano": 0.0047, "t3a.micro": 0.0094, "t3a.small": 0.0188,
    "t3a.medium": 0.0376, "t3a.large": 0.0752, "t3a.xlarge": 0.1504,
    "t4g.nano": 0.0047, "t4g.micro": 0.0084, "t4g.small": 0.0168,
    "t4g.medium": 0.0336, "t4g.large": 0.0672, "t4g.xlarge": 0.1344,
    # m-family (general purpose)
    "m1.small": 0.044, "m1.medium": 0.087, "m1.large": 0.175,
    "m3.medium": 0.067, "m3.large": 0.133,
    "m4.large": 0.10, "m4.xlarge": 0.20, "m4.2xlarge": 0.40, "m4.4xlarge": 0.80,
    "m5.large": 0.096, "m5.xlarge": 0.192, "m5.2xlarge": 0.384,
    "m5.4xlarge": 0.768, "m5.8xlarge": 1.536, "m5.12xlarge": 2.304,
    "m5a.large": 0.086, "m5a.xlarge": 0.172, "m5a.2xlarge": 0.344,
    "m5a.4xlarge": 0.688, "m6i.large": 0.096, "m6i.xlarge": 0.192,
    "m6i.2xlarge": 0.384, "m6i.4xlarge": 0.768,
    "m6g.large": 0.0771, "m6g.xlarge": 0.1542, "m6g.2xlarge": 0.3084,
    "m7g.large": 0.0848, "m7g.xlarge": 0.1696, "m7g.2xlarge": 0.3392,
    # c-family (compute optimised)
    "c1.medium": 0.13, "c3.large": 0.105, "c3.xlarge": 0.21,
    "c4.large": 0.10, "c4.xlarge": 0.199,
    "c5.large": 0.085, "c5.xlarge": 0.17, "c5.2xlarge": 0.34,
    "c5.4xlarge": 0.68, "c5.9xlarge": 1.53,
    "c5a.large": 0.077, "c5a.xlarge": 0.154, "c5a.2xlarge": 0.308,
    "c6i.large": 0.085, "c6i.xlarge": 0.17, "c6i.2xlarge": 0.34,
    "c6g.large": 0.068, "c6g.xlarge": 0.136, "c6g.2xlarge": 0.272,
    "c7g.large": 0.0727, "c7g.xlarge": 0.1454,
    # r-family (memory optimised)
    "r3.large": 0.166, "r3.xlarge": 0.333,
    "r4.large": 0.133, "r4.xlarge": 0.266,
    "r5.large": 0.126, "r5.xlarge": 0.252, "r5.2xlarge": 0.504,
    "r5.4xlarge": 1.008,
    "r5a.large": 0.113, "r5a.xlarge": 0.226, "r5a.2xlarge": 0.452,
    "r6i.large": 0.126, "r6i.xlarge": 0.252, "r6i.2xlarge": 0.504,
    "r6g.large": 0.1008, "r6g.xlarge": 0.2016,
    # a-family (arm general)
    "a1.large": 0.0651, "a1.xlarge": 0.1302, "a1.2xlarge": 0.2604,
    # x/i/d family small entries
    "x1e.xlarge": 1.337, "i3.large": 0.156, "i3.xlarge": 0.312,
    "d2.xlarge": 0.69, "g4dn.xlarge": 0.526, "p3.2xlarge": 3.06,
}

# Fallback baseline when the exact type is unknown (per vCPU-hour,
# sized between the m5 ($0.096/2vCPU) and c5 ($0.085/2vCPU) families).
FALLBACK_USD_PER_VCPU_HOUR = 0.042


def estimate_hourly_cost(instance_type: str | None, vcpu_count: int | None = None) -> float:
    """Return an *estimated* on-demand hourly cost (USD) for an instance type.

    Never used as billing data - every caller must label output as
    'estimated'.
    """
    if instance_type and instance_type in INSTANCE_HOURLY_PRICES:
        return INSTANCE_HOURLY_PRICES[instance_type]
    if instance_type:
        # unknown type: try to infer vCPU from common size suffixes
        inferred_vcpu = _vcpu_from_size(instance_type)
        if inferred_vcpu:
            return round(inferred_vcpu * FALLBACK_USD_PER_VCPU_HOUR, 4)
    if vcpu_count:
        return round(vcpu_count * FALLBACK_USD_PER_VCPU_HOUR, 4)
    # smallest sensible default (t3.micro)
    return 0.0104


_SIZE_VCPU: dict[str, int] = {
    "nano": 1, "micro": 1, "small": 1, "medium": 2, "large": 2,
    "xlarge": 4, "2xlarge": 8, "3xlarge": 12, "4xlarge": 16,
    "6xlarge": 24, "8xlarge": 32, "9xlarge": 36, "10xlarge": 40,
    "12xlarge": 48, "16xlarge": 64, "18xlarge": 72, "24xlarge": 96,
    "metal": 96,
}


def _vcpu_from_size(instance_type: str) -> int | None:
    if not instance_type or "." not in instance_type:
        return None
    size = instance_type.rsplit(".", 1)[-1]
    return _SIZE_VCPU.get(size)


def estimate_monthly_cost(instance_type: str | None, vcpu_count: int | None = None) -> float:
    """ESTIMATE ONLY: Monthly Cost = Hourly Cost x 720 (per project rule)."""
    return round(estimate_hourly_cost(instance_type, vcpu_count) * 720, 2)


def suggest_downsize(instance_type: str | None) -> str | None:
    """Suggest the next smaller instance type in the same family
    (used for RIGHTSIZE recommendations). Returns None when already at
    the smallest size of its family."""
    if not instance_type or "." not in instance_type:
        return None
    family, size = instance_type.split(".", 1)
    ladder = ["micro", "small", "medium", "large", "xlarge", "2xlarge", "4xlarge",
              "8xlarge", "12xlarge", "16xlarge", "24xlarge"]
    try:
        idx = ladder.index(size)
    except ValueError:
        return None
    if idx == 0:
        return None
    return f"{family}.{ladder[idx - 1]}"
