source /opt/ros/jazzy/setup.bash 2>/dev/null
echo "GZ:"; gz sim --version 2>&1 | head -3; which gz
echo "BLENDER:"; blender --version 2>&1 | head -1; which blender
echo "PKGS:"; dpkg -l | grep ^ii | grep -E "gz-|blender|lanelet2|ros-gz" | awk "{print \$2, \$3}" | head -25
echo "ROSBASE:"; dpkg -l | grep ^ii | grep -E "ros-jazzy-(ros-base|desktop|simulation|perception)" | awk "{print \$2}"
echo "LANELET:"; ls /opt/ros/jazzy/include/ 2>/dev/null | grep -i lanelet | head -5
echo "AUTOWARE:"; ls -d /opt/autoware* /root/autoware* 2>/dev/null
echo "PYTHON:"; python3 --version
