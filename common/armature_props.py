import bpy
from bpy.types import Armature, Bone, Action
from typing import List, Set

class ArmatureHelper:
    def __init__(self, armature: bpy.types.Object):
        self.armature = armature

    def anm_bones(self) -> List[bpy.types.PoseBone]:
        """
        Return the bones displayed in the Action channels, including those affected by custom properties.
        """
        action = self.armature.animation_data.action
        anm_bones = list()

        for curve in action.fcurves:
            # Extract the data path and check if it relates to a bone or custom property
            data_path = curve.data_path.rpartition('.')[0]
            if data_path.startswith("pose.bones["):
                # Extract bone name from the path
                bone_name = data_path.split('"')[1]  # The bone name is enclosed in quotes
                if bone_name in self.armature.pose.bones:
                    bone = self.armature.pose.bones[bone_name]
                    anm_bones.append(bone)

        # Return unique bones
        return list(dict.fromkeys(anm_bones))
	
	
class AnmArmature:
	armature: Armature

	def __init__(self, arm_obj):
		self.armature = arm_obj
	
	@property
	def name(self) -> str:
		if ' [C]' in self.armature.name:
			return self.armature.name.removesuffix(' [C]')
		else:
			return self.armature.name

	@property
	def chunk_path(self) -> str:
		return self.armature.xfbin_clump_data.path
	
	@property
	def action(self) -> Action:
		return self.armature.animation_data.action
	
	@property
	def bones(self) -> List[str]:
		bones = self.armature.data.bones

		return [bone.name for bone in bones  if not 'lod' in bone.name]
	
	@property
	def anm_bones(self) -> List[Bone]:
		"""
		Return the bones displayed in the Action channels. 
		"""
		action = self.armature.animation_data.action
		anm_bones = list()

		for curve in action.fcurves:
			data_path = curve.data_path.rpartition('.')[0]
			if (data_path is not ""):
				bone = self.armature.path_resolve(data_path)
				anm_bones.append(bone)

		return list(dict.fromkeys(anm_bones)) # Get unique keys and return as list
	
	@property
	def materials(self) -> List[str]:
		models = [model.name for model in self.armature.children if not 'lod' in model.name]
		materials = list()
		for model in models:
			for slot in bpy.data.objects[model].material_slots:
				if not slot.material.name in materials:
					materials.append(slot.material.name)
		
		return materials
		
	@property
	def models(self) -> List[str]:
		models = [model.name for model in self.armature.children if not 'lod' in model.name]
		
		return models
	
	
	@property
	def model_indices(self) -> List[int]:
		return [self.models.index(chunk) for chunk in self.models]