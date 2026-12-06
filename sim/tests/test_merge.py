import unittest

from sim.har_catalog import merge_page_loads, remap_analysis


def tool(name, method, path, page_load=False, ajax=False):
    return {"name": name, "description": name, "method": method, "path": path, "page_load": page_load, "ajax": ajax}


class MergeTest(unittest.TestCase):
    def test_merges_page_load_into_full_postback_only(self):
        catalog = {"tools": [tool("get_buscar", "GET", "h/Buscar.aspx", page_load=True),
                             tool("post_buscar_btn", "POST", "h/Buscar.aspx"),
                             tool("post_buscar_ddl", "POST", "h/Buscar.aspx", ajax=True),
                             tool("get_inicio", "GET", "h/Inicio.aspx", page_load=True)]}
        merged, mapping = merge_page_loads(catalog)
        self.assertEqual(mapping, {"get_buscar": ["post_buscar_btn"]})
        self.assertEqual([t["name"] for t in merged["tools"]], ["post_buscar_btn", "post_buscar_ddl", "get_inicio"])
        self.assertEqual(len(catalog["tools"]), 4)
        analysis = {"scenarios": [{"expected_steps": [{"expected_tool": "get_buscar"}, {"expected_tool": "post_buscar_btn"}]}]}
        steps = remap_analysis(analysis, mapping)["scenarios"][0]["expected_steps"]
        self.assertEqual([s["expected_tool"] for s in steps], ["post_buscar_btn"])


if __name__ == "__main__":
    unittest.main()
