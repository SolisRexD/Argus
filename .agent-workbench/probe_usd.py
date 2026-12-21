from pxr import Usd, UsdSemantics
print("LabelsAPI attrs:", UsdSemantics.LabelsAPI.GetSchemaAttributeNames(False))
print("Tokens:", [n for n in dir(UsdSemantics.Tokens) if not n.startswith("_")][:12])
reg = Usd.SchemaRegistry()
print("SemanticsAPI registered:", reg.FindAPISchemaType("SemanticsAPI") if hasattr(reg, "FindAPISchemaType") else "n/a")